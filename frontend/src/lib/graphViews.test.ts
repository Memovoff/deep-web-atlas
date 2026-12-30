import { describe, expect, it } from 'vitest';
import type {
  CompareResponse,
  GraphEdge,
  GraphNode,
  GraphResponse,
} from '../api/types';
import {
  aggregateByCommunities,
  aggregateByDomain,
  applyComparisonOverlay,
  collapseLeafPages,
  computeMapGraph,
  louvainCommunities,
  matchHighlightNodes,
} from './graphViews';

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

function edge(id: string, from: string, to: string, extra: Partial<GraphEdge> = {}): GraphEdge {
  return {
    id,
    source: from,
    target: to,
    from_node_id: from,
    to_node_id: to,
    type: 'LINKS_TO',
    style: 'link',
    is_real_link: true,
    evidence_url: 'https://a.example/',
    evidence_snippet: null,
    detection_method: 'html_anchor',
    discovered_at: null,
    confidence: 1,
    verification_status: 'confirmed',
    workspace_id: 'w1',
    is_demo: false,
    meta: {},
    ...extra,
  };
}

function response(nodes: GraphNode[], edges: GraphEdge[]): GraphResponse {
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

const pages = [
  node('p1', 'PAGE', 'Климатические данные', {
    url: 'https://data.example/climate',
    domain: 'data.example',
    description: 'Открытый реестр наблюдений',
  }),
  node('p2', 'PAGE', 'Методика', { url: 'https://data.example/methods', domain: 'data.example' }),
  node('domain', 'DOMAIN', 'data.example', { url: 'https://data.example/', domain: 'data.example' }),
  node('topic', 'TOPIC', 'Открытые данные', {
    meta: { members: [{ id: 'x', title: 'Скрытый участник', type: 'PAGE' }] },
  }),
  node('person', 'PERSON', 'Исследователь', { url: 'https://other.example/team' }),
];

describe('matchHighlightNodes', () => {
  it('matches titles, descriptions, URLs and cluster members', () => {
    const data = response(pages, []);
    expect(matchHighlightNodes(data, 'климат')).toEqual(new Set(['p1']));
    expect(matchHighlightNodes(data, 'наблюдений')).toEqual(new Set(['p1']));
    expect(matchHighlightNodes(data, 'other.example')).toEqual(new Set(['person']));
    expect(matchHighlightNodes(data, 'скрытый участник')).toEqual(new Set(['topic']));
    expect(matchHighlightNodes(data, 'совпадений нет').size).toBe(0);
    expect(matchHighlightNodes(data, '   ').size).toBe(0);
    expect(matchHighlightNodes(null, 'климат').size).toBe(0);
  });
});

describe('aggregateByDomain', () => {
  it('merges pages, sites and domains of one site and preserves semantic nodes', () => {
    const edges = [
      edge('e1', 'p1', 'p2'),
      edge('e2', 'p1', 'domain', { type: 'SAME_DOMAIN', style: 'structural' }),
      edge('e3', 'p1', 'topic', { type: 'MENTIONS', style: 'semantic', evidence_snippet: 'цитата' }),
      edge('e4', 'p2', 'topic', { type: 'MENTIONS', style: 'semantic' }),
    ];
    const data = response(pages, edges);
    const grouped = aggregateByDomain(data);
    expect(grouped.nodes.map((item) => item.id).sort()).toEqual([
      'cluster:data.example',
      'person',
      'topic',
    ]);
    const cluster = grouped.nodes.find((item) => item.id === 'cluster:data.example')!;
    expect(cluster.type).toBe('CLUSTER');
    expect(cluster.meta.kind).toBe('domain_cluster');
    expect(cluster.meta.members_total).toBe(3);
    expect(cluster.meta.internal_edges).toBe(1);
    expect(cluster.domain).toBe('data.example');
    // Two semantic links from the group to the same topic are merged into one edge.
    const toTopic = grouped.edges.filter((item) => item.to_node_id === 'topic');
    expect(toTopic).toHaveLength(1);
    expect(toTopic[0].evidence_count).toBe(2);
    expect(toTopic[0].edge_ids?.sort()).toEqual(['e3', 'e4']);
    expect(toTopic[0].evidence_snippet).toBe('цитата');
    expect(grouped.meta.grouped_by_domain).toBe(true);
    // Input is not mutated.
    expect(data.nodes).toHaveLength(5);
    expect(data.edges).toHaveLength(4);
  });

  it('prefers confirmed higher-confidence edge when merging parallel cluster edges', () => {
    const edges = [
      edge('e1', 'p1', 'topic', {
        type: 'MENTIONS',
        style: 'semantic',
        verification_status: 'unverified',
        confidence: 0.4,
      }),
      edge('e2', 'p2', 'topic', {
        type: 'MENTIONS',
        style: 'semantic',
        verification_status: 'confirmed',
        confidence: 0.9,
        evidence_snippet: 'подтверждено',
      }),
    ];
    const grouped = aggregateByDomain(response(pages, edges));
    const merged = grouped.edges.find((item) => item.to_node_id === 'topic')!;
    expect(merged.verification_status).toBe('confirmed');
    expect(merged.confidence).toBe(0.9);
    expect(merged.evidence_count).toBe(2);
  });
});

describe('Louvain communities', () => {
  it('keeps isolated nodes separate and groups a connected triangle deterministically', () => {
    const nodes = [
      node('a', 'TOPIC', 'A'),
      node('b', 'TOPIC', 'B'),
      node('c', 'TOPIC', 'C'),
      node('solo', 'TOPIC', 'Одиночка'),
    ];
    const edges = [
      edge('e1', 'a', 'b', { type: 'RELATED_TO', style: 'semantic' }),
      edge('e2', 'b', 'c', { type: 'RELATED_TO', style: 'semantic' }),
      edge('e3', 'c', 'a', { type: 'RELATED_TO', style: 'semantic' }),
    ];
    const data = response(nodes, edges);
    const first = louvainCommunities(data);
    const second = louvainCommunities(data);
    expect(Array.from(first.entries())).toEqual(Array.from(second.entries()));
    const groupContaining = (id: string) =>
      Array.from(first.values()).find((members) => members.includes(id))!;
    expect(groupContaining('a').sort()).toEqual(['a', 'b', 'c']);
    expect(groupContaining('solo')).toEqual(['solo']);

    const aggregated = aggregateByCommunities(data);
    const clusters = aggregated.nodes.filter((item) => item.type === 'CLUSTER');
    expect(clusters).toHaveLength(1);
    expect(clusters[0].meta.kind).toBe('community');
    expect(clusters[0].meta.members_total).toBe(3);
    expect(aggregated.nodes.some((item) => item.id === 'solo')).toBe(true);
    expect(aggregated.edges).toHaveLength(0);
  });

  it('groups two tight clusters with a single weak bridge into separate communities', () => {
    const nodes = ['a1', 'a2', 'a3', 'b1', 'b2', 'b3'].map((id) => node(id, 'TOPIC', id));
    const edges = [
      edge('e1', 'a1', 'a2', { type: 'RELATED_TO', style: 'semantic' }),
      edge('e2', 'a2', 'a3', { type: 'RELATED_TO', style: 'semantic' }),
      edge('e3', 'a3', 'a1', { type: 'RELATED_TO', style: 'semantic' }),
      edge('e4', 'b1', 'b2', { type: 'RELATED_TO', style: 'semantic' }),
      edge('e5', 'b2', 'b3', { type: 'RELATED_TO', style: 'semantic' }),
      edge('e6', 'b3', 'b1', { type: 'RELATED_TO', style: 'semantic' }),
      edge('bridge', 'a1', 'b1', { type: 'RELATED_TO', style: 'semantic' }),
    ];
    const communities = louvainCommunities(response(nodes, edges));
    const groups = Array.from(communities.values()).map((members) => [...members].sort());
    expect(groups).toHaveLength(2);
    expect(groups).toContainEqual(['a1', 'a2', 'a3']);
    expect(groups).toContainEqual(['b1', 'b2', 'b3']);
  });

  it('returns each node as a singleton when there are no edges', () => {
    const data = response([node('a', 'TOPIC', 'A'), node('b', 'TOPIC', 'B')], []);
    const communities = louvainCommunities(data);
    expect(communities.size).toBe(2);
    expect(Array.from(communities.values()).every((members) => members.length === 1)).toBe(true);
    const aggregated = aggregateByCommunities(data);
    expect(aggregated.nodes.every((item) => item.type !== 'CLUSTER')).toBe(true);
  });
});

describe('collapseLeafPages', () => {
  it('collapses leaf pages sharing a neighbour and isolated pages into separate groups', () => {
    const nodes = [
      node('hub', 'TOPIC', 'Хаб'),
      node('other', 'TOPIC', 'Другой хаб'),
      node('leaf1', 'PAGE', 'Лист 1'),
      node('leaf2', 'PAGE', 'Лист 2'),
      node('single', 'PAGE', 'Одинокий лист'),
      node('orphan1', 'PAGE', 'Сирота 1'),
      node('orphan2', 'PAGE', 'Сирота 2'),
    ];
    const edges = [
      edge('e1', 'hub', 'leaf1', { type: 'ABOUT', style: 'semantic' }),
      edge('e2', 'hub', 'leaf2', { type: 'ABOUT', style: 'semantic' }),
      edge('e3', 'other', 'single', { type: 'ABOUT', style: 'semantic' }),
      // Structural membership edges are ignored for leaf detection.
      edge('s1', 'leaf1', 'hub', { type: 'SAME_DOMAIN', style: 'structural' }),
      edge('s2', 'leaf2', 'hub', { type: 'SAME_DOMAIN', style: 'structural' }),
      edge('s3', 'single', 'other', { type: 'SAME_DOMAIN', style: 'structural' }),
    ];
    const collapsed = collapseLeafPages(response(nodes, edges));
    const cluster = collapsed.nodes.find((item) => item.id === 'leaves:hub')!;
    expect(cluster.meta.kind).toBe('leaves');
    expect(cluster.meta.members_total).toBe(2);
    expect(cluster.meta.parent_node_id).toBe('hub');
    expect(collapsed.nodes.some((item) => item.id === 'leaf1')).toBe(false);
    // A single leaf is not worth collapsing and stays on the sheet.
    expect(collapsed.nodes.some((item) => item.id === 'single')).toBe(true);
    expect(collapsed.nodes.find((item) => item.id === 'leaves:isolated')?.meta.members_total).toBe(2);
    expect(collapsed.edges).toHaveLength(4);
    expect(collapsed.nodes.find((item) => item.id === 'hub')?.degree).toBe(2);
  });
});

describe('comparison overlay and computeMapGraph', () => {
  const side = (nodeId: string, snapshotId: string, extra: Partial<Record<string, unknown>> = {}) => ({
    node_id: nodeId,
    snapshot_id: snapshotId,
    crawl_job_id: 'job-b',
    title: nodeId,
    description: null,
    url: `https://data.example/${nodeId}`,
    requested_url: `https://data.example/${nodeId}`,
    canonical_url: null,
    http_status: 200,
    content_type: 'text/html',
    language: 'ru',
    content_hash: 'hash',
    word_count: 10,
    fetched_at: '2026-01-01T00:00:00Z',
    etag: null,
    last_modified: null,
    outcome: 'fetched',
    availability_status: 'available',
    freshness_status: 'current',
    error_code: null,
    ...extra,
  });

  const comparison = {
    workspace_id: 'w1',
    base_job: { id: 'job-a', snapshot_count: 2, partial: false },
    head_job: { id: 'job-b', snapshot_count: 2, partial: true },
    summary: {
      added: 1,
      changed: 1,
      removed: 1,
      unchanged: 1,
      not_checked: 1,
      links_added: 1,
      links_removed: 1,
      links_sources_not_compared: 0,
    },
    pages: {
      added: [
        {
          node_id: 'new',
          url: 'https://data.example/new',
          title: 'Новая',
          node: side('new', 's-new'),
          reason: 'not_successfully_observed_in_base',
        },
      ],
      changed: [
        {
          node_id: 'p1',
          url: 'https://data.example/climate',
          node: side('p1', 's-head'),
          content_changed: true,
          changed_fields: ['content_hash', 'title'],
          old: side('p1', 's-base'),
          new: side('p1', 's-head'),
          reason: 'page_changed_between_crawls',
        },
      ],
      removed: [
        {
          node_id: 'gone',
          url: 'https://data.example/gone',
          title: 'Исчезла',
          node: side('gone', 's-old'),
          base: side('gone', 's-old'),
          head_http_status: 404,
          availability_status: 'not_found',
          snapshot_id: 's-gone',
          confirmed: true,
          reason: 'http_404',
        },
      ],
      unchanged: [
        {
          node_id: 'p2',
          url: 'https://data.example/methods',
          title: 'Методика',
          content_hash: 'hash',
          base_snapshot_id: 's-p2-a',
          head_snapshot_id: 's-p2-b',
          fetched_at: '2026-01-01T00:00:00Z',
        },
      ],
      not_checked: [
        {
          node_id: 'domain',
          url: 'https://data.example/',
          title: 'data.example',
          base: side('domain', 's-domain-old'),
          head: null,
          status: 'not_observed',
          reason: 'not_checked_in_head_crawl',
          detail: 'не проверялась',
        },
      ],
    },
    links: {
      added: [
        {
          source_node_id: 'p2',
          source_title: 'Методика',
          source_url: 'https://data.example/methods',
          target_url: 'https://data.example/new',
          target_node_id: 'new',
          anchor: 'новая ссылка',
          is_external: false,
          snapshot_id: 's-head',
        },
        {
          source_node_id: 'p2',
          source_title: 'Методика',
          source_url: 'https://data.example/methods',
          target_url: 'https://external.example/paper',
          target_node_id: null,
          anchor: 'внешняя',
          is_external: true,
          snapshot_id: 's-head',
        },
      ],
      removed: [
        {
          source_node_id: 'p2',
          source_title: 'Методика',
          source_url: 'https://data.example/methods',
          target_url: 'https://data.example/gone',
          target_node_id: 'gone',
          anchor: null,
          is_external: false,
          snapshot_id: 's-p2-a',
          reason: 'link_absent_in_head_successful_page',
        },
      ],
      sources_not_compared: [],
    },
    coverage: { base_partial: false, head_partial: true, notes: ['Проверяемый обход частичный'] },
    meta: { generated_at: '2026-01-01T00:00:00Z', content_hash_based: true, removal_policy: 'only_direct_http_404_or_410' },
  } as unknown as CompareResponse;

  it('marks statuses, creates ghosts and leaves the source graph untouched', () => {
    const data = response(pages, [edge('e1', 'p1', 'p2'), edge('e2', 'p2', 'topic')]);
    const overlaid = applyComparisonOverlay(data, comparison);
    const byId = new Map(overlaid.nodes.map((item) => [item.id, item]));
    expect(byId.get('p1')?.meta.compare_status).toBe('changed');
    expect(byId.get('p2')?.meta.compare_status).toBe('unchanged');
    expect(byId.get('domain')?.meta.compare_status).toBe('not_checked');
    expect(byId.get('new')?.meta.compare_status).toBe('added');
    expect(byId.get('new')?.meta.ghost).toBe(true);
    expect(byId.get('gone')?.meta.compare_status).toBe('removed');
    expect(byId.get('gone')?.meta.ghost).toBe(true);
    // Synthetic link to an external URL without a stored target gets a placeholder node.
    const external = overlaid.nodes.find((item) => item.id === 'compare:https://external.example/paper');
    expect(external?.meta.compare_status).toBe('added');
    // New link to page "new" reuses the overlaid node; removed link to "gone" reuses its ghost.
    expect(overlaid.edges.some((item) => item.source === 'p2' && item.target === 'new')).toBe(true);
    expect(overlaid.edges.some((item) => item.source === 'p2' && item.target === 'gone')).toBe(true);
    expect(overlaid.edges.every((item) => !item.from_node_id.startsWith('compare-link'))).toBe(true);
    // Original data is not mutated.
    expect(data.nodes.some((item) => item.id === 'new')).toBe(false);
    expect(data.nodes.find((item) => item.id === 'p1')?.meta.compare_status).toBeUndefined();
  });

  it('adds synthetic comparison edges when no stored edge exists', () => {
    const data = response(pages, []);
    const singleLink = {
      ...comparison,
      pages: {
        ...comparison.pages,
        added: [],
        removed: [],
        changed: [],
        unchanged: [],
        not_checked: [],
      },
      links: {
        ...comparison.links,
        added: [
          {
            source_node_id: 'p1',
            source_title: 'Климатические данные',
            source_url: 'https://data.example/climate',
            target_url: 'https://data.example/brand-new',
            target_node_id: null,
            anchor: null,
            is_external: false,
            snapshot_id: 's-head',
          },
        ],
        removed: [],
      },
    } as unknown as CompareResponse;
    const overlaid = applyComparisonOverlay(data, singleLink);
    const synthetic = overlaid.edges.find((item) => item.id.startsWith('compare-link:'));
    expect(synthetic).toBeDefined();
    expect(synthetic?.meta.compare_status).toBe('added');
    expect(synthetic?.to_node_id.startsWith('compare:')).toBe(true);
    expect(overlaid.nodes.find((item) => item.id === synthetic?.to_node_id)?.meta.ghost).toBe(true);
  });

  it('ignores comparison data from another workspace', () => {
    const data = response(pages, []);
    const foreign = { ...comparison, workspace_id: 'other' };
    expect(applyComparisonOverlay(data, foreign)).toBe(data);
  });

  it('computeMapGraph applies view first and overlay on top without mutating input', () => {
    const data = response(pages, [edge('e1', 'p1', 'p2')]);
    const aggregate = computeMapGraph(data, 'aggregate', null);
    expect(aggregate.nodes.some((item) => item.id === 'cluster:data.example')).toBe(true);
    expect(computeMapGraph(data, 'degree', null).nodes).toHaveLength(5);
    expect(computeMapGraph(data, 'normal', comparison).nodes.some((item) => item.id === 'gone')).toBe(true);
    const withOverlay = computeMapGraph(data, 'normal', comparison);
    expect(withOverlay.nodes.find((item) => item.id === 'new')?.meta.ghost).toBe(true);
    expect(data.nodes.some((item) => item.id === 'new')).toBe(false);
  });
});
