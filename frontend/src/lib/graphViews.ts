import type {
  CompareResponse,
  GraphEdge,
  GraphNode,
  GraphResponse,
  MapViewMode,
  NodeType,
  VerificationStatus,
} from '../api/types';

const STATUS_PRIORITY: Record<string, number> = {
  confirmed: 3,
  unverified: 2,
  hypothesis: 1,
  rejected: 0,
};

const STYLE_ORDER: Record<string, number> = {
  link: 0,
  structural: 1,
  semantic: 2,
  hypothesis: 3,
};

const MAX_MEMBERS = 40;

export interface ComputedMapGraph {
  /** Graph representation for the map; raw `graph` stays untouched for lists/export. */
  graph: GraphResponse;
  /** Synthetic cluster ids by kind for dossier/labels. */
  clusters: Map<string, GraphNode>;
}

function recalcDegrees(nodes: GraphNode[], edges: GraphEdge[]): void {
  const degree = new Map<string, number>();
  for (const node of nodes) degree.set(node.id, 0);
  for (const edge of edges) {
    degree.set(edge.from_node_id, (degree.get(edge.from_node_id) ?? 0) + 1);
    degree.set(edge.to_node_id, (degree.get(edge.to_node_id) ?? 0) + 1);
  }
  for (const node of nodes) node.degree = degree.get(node.id) ?? 0;
}

function clusterFromMembers(
  id: string,
  title: string,
  description: string,
  members: GraphNode[],
  kind: string,
  extraMeta: Record<string, unknown> = {},
): GraphNode {
  const typeCounts: Record<string, number> = {};
  for (const member of members) {
    typeCounts[member.type] = (typeCounts[member.type] ?? 0) + 1;
  }
  const sorted = [...members].sort(
    (a, b) => (b.degree ?? 0) - (a.degree ?? 0) || a.title.localeCompare(b.title, 'ru'),
  );
  return {
    id,
    type: 'CLUSTER',
    canonical_key: id,
    title,
    url: null,
    domain: typeof extraMeta.domain === 'string' ? extraMeta.domain : null,
    description,
    source_id: null,
    confidence: 1,
    verification_status: 'confirmed' as VerificationStatus,
    is_demo: members.every((member) => member.is_demo),
    meta: {
      kind,
      members: sorted.slice(0, MAX_MEMBERS).map((member) => ({
        id: member.id,
        title: member.title,
        type: member.type,
        url: member.url,
        is_demo: member.is_demo,
      })),
      members_total: members.length,
      type_counts: typeCounts,
      internal_edges: 0,
      ...extraMeta,
    },
    discovered_at: members
      .map((member) => member.discovered_at)
      .filter((value): value is string => Boolean(value))
      .sort()[0] ?? null,
    updated_at: members
      .map((member) => member.updated_at)
      .filter((value): value is string => Boolean(value))
      .sort()
      .at(-1) ?? null,
    degree: 0,
    role: null,
    tags: [],
  };
}

function mergeGroupedEdges(
  edges: GraphEdge[],
  mapping: Map<string, string>,
  clusters: Map<string, GraphNode>,
): GraphEdge[] {
  const grouped = new Map<string, GraphEdge>();
  for (const edge of edges) {
    const from = mapping.get(edge.from_node_id) ?? edge.from_node_id;
    const to = mapping.get(edge.to_node_id) ?? edge.to_node_id;
    if (from === to && clusters.has(from) && edge.from_node_id !== edge.to_node_id) {
      const cluster = clusters.get(from);
      if (cluster && edge.type !== 'SAME_DOMAIN') {
        cluster.meta.internal_edges = Number(cluster.meta.internal_edges ?? 0) + 1;
      }
      continue;
    }
    if (from === to) continue;
    const key = `${from}→${to}::${edge.type}`;
    const existing = grouped.get(key);
    if (!existing) {
      grouped.set(key, {
        ...edge,
        id: edge.id,
        source: from,
        target: to,
        from_node_id: from,
        to_node_id: to,
        evidence_count: edge.evidence_count ?? 1,
        edge_ids: edge.edge_ids ? [...edge.edge_ids] : [edge.id],
        evidence: edge.evidence ? [...edge.evidence] : [],
        meta: { ...(edge.meta ?? {}) },
      });
      continue;
    }
    const existingCount = existing.evidence_count ?? 1;
    const edgeCount = edge.evidence_count ?? 1;
    existing.evidence_count = existingCount + edgeCount;
    existing.edge_ids = Array.from(new Set([...(existing.edge_ids ?? [existing.id]), ...(edge.edge_ids ?? [edge.id])]));
    existing.evidence = [...(existing.evidence ?? []), ...(edge.evidence ?? [])].slice(0, 20);
    const existingPriority = STATUS_PRIORITY[existing.verification_status] ?? 0;
    const edgePriority = STATUS_PRIORITY[edge.verification_status] ?? 0;
    if (
      edgePriority > existingPriority ||
      (edgePriority === existingPriority && edge.confidence > existing.confidence)
    ) {
      const keep = {
        evidence_count: existing.evidence_count,
        edge_ids: existing.edge_ids,
        evidence: existing.evidence,
      };
      Object.assign(existing, edge, {
        source: from,
        target: to,
        from_node_id: from,
        to_node_id: to,
        ...keep,
      });
    }
    existing.verification_status =
      (STATUS_PRIORITY[edge.verification_status] ?? 0) >
      (STATUS_PRIORITY[existing.verification_status] ?? 0)
        ? edge.verification_status
        : existing.verification_status;
  }
  return Array.from(grouped.values()).sort(
    (a, b) =>
      (STYLE_ORDER[a.style] ?? 9) - (STYLE_ORDER[b.style] ?? 9) ||
      b.confidence - a.confidence ||
      a.type.localeCompare(b.type) ||
      a.evidence_url.localeCompare(b.evidence_url),
  );
}

function remapGraph(
  data: GraphResponse,
  groups: Map<string, { members: GraphNode[]; cluster: GraphNode | null }>,
): GraphResponse {
  const nodes: GraphNode[] = [];
  const mapping = new Map<string, string>();
  const clusters = new Map<string, GraphNode>();
  const emitted = new Set<string>();
  for (const node of data.nodes) {
    const group = groups.get(node.id);
    if (group?.cluster) {
      mapping.set(node.id, group.cluster.id);
      if (!emitted.has(group.cluster.id)) {
        nodes.push(group.cluster);
        clusters.set(group.cluster.id, group.cluster);
        emitted.add(group.cluster.id);
      }
    } else {
      mapping.set(node.id, node.id);
      if (!emitted.has(node.id)) {
        nodes.push({ ...node, meta: { ...(node.meta ?? {}) } });
        emitted.add(node.id);
      }
    }
  }
  const edges = mergeGroupedEdges(data.edges, mapping, clusters);
  recalcDegrees(nodes, edges);
  return {
    ...data,
    nodes,
    edges,
    meta: {
      ...data.meta,
      shown_nodes: nodes.length,
      shown_edges: edges.length,
      grouped_by_domain: data.meta.grouped_by_domain || Array.from(clusters.values()).some((c) => c.meta.kind === 'domain_cluster'),
    },
  };
}

function nodeSite(node: GraphNode): string | null {
  if (node.domain) return node.domain.toLowerCase();
  if (node.url) {
    try {
      return new URL(node.url).hostname.toLowerCase().replace(/^www\./, '');
    } catch {
      return null;
    }
  }
  return null;
}

export function aggregateByDomain(data: GraphResponse): GraphResponse {
  const groups = new Map<string, { members: GraphNode[]; cluster: GraphNode | null }>();
  const bySite = new Map<string, GraphNode[]>();
  const mergeable = new Set(['PAGE', 'WEBSITE', 'DOMAIN']);
  for (const node of data.nodes) {
    if (node.type === 'CLUSTER') {
      groups.set(node.id, { members: [node], cluster: null });
      continue;
    }
    const site = nodeSite(node);
    if (mergeable.has(node.type) && site) {
      const list = bySite.get(site);
      if (list) list.push(node);
      else bySite.set(site, [node]);
    }
  }
  for (const [site, members] of bySite.entries()) {
    const cluster = clusterFromMembers(
      `cluster:${site}`,
      site,
      `Группа домена ${site}`,
      members,
      'domain_cluster',
      { domain: site },
    );
    for (const member of members) groups.set(member.id, { members, cluster });
  }
  return remapGraph(data, groups);
}

/**
 * Deterministic single-level Louvain modularity clustering on an undirected
 * projection of the map. Isolated nodes are never merged.
 */
export function louvainCommunities(data: GraphResponse): Map<string, string[]> {
  const nodeIds = data.nodes.map((node) => node.id).sort();
  const known = new Set(nodeIds);
  const adjacency = new Map<string, Map<string, number>>();
  const degree = new Map<string, number>();
  for (const id of nodeIds) {
    adjacency.set(id, new Map());
    degree.set(id, 0);
  }
  let totalWeight = 0;
  for (const edge of data.edges) {
    const a = edge.from_node_id;
    const b = edge.to_node_id;
    if (a === b || !known.has(a) || !known.has(b)) continue;
    // One observation has weight 1; repeated evidence adds a small stable boost.
    const weight = 1 + Math.min(1.5, Math.log1p(Math.max(0, (edge.evidence_count ?? 1) - 1)) * 0.35);
    const add = (from: string, to: string, w: number) => {
      const row = adjacency.get(from)!;
      row.set(to, (row.get(to) ?? 0) + w);
    };
    add(a, b, weight);
    add(b, a, weight);
    degree.set(a, (degree.get(a) ?? 0) + weight);
    degree.set(b, (degree.get(b) ?? 0) + weight);
    totalWeight += weight;
  }
  if (totalWeight <= 0) {
    return new Map(nodeIds.map((id) => [id, [id]]));
  }
  const m2 = 2 * totalWeight;
  const community = new Map<string, string>(nodeIds.map((id) => [id, id]));
  const totalDegree = new Map<string, number>(nodeIds.map((id) => [id, degree.get(id) ?? 0]));
  for (let iteration = 0; iteration < 30; iteration += 1) {
    let moved = false;
    for (const id of nodeIds) {
      const current = community.get(id)!;
      const k = degree.get(id) ?? 0;
      if (k <= 0) continue;
      totalDegree.set(current, (totalDegree.get(current) ?? 0) - k);
      const weightsByCommunity = new Map<string, number>();
      for (const [neighbor, weight] of adjacency.get(id)!) {
        const comm = community.get(neighbor);
        if (!comm) continue;
        weightsByCommunity.set(comm, (weightsByCommunity.get(comm) ?? 0) + weight);
      }
      let bestCommunity = current;
      let bestScore = (weightsByCommunity.get(current) ?? 0) - ((totalDegree.get(current) ?? 0) * k) / m2;
      const candidates = Array.from(weightsByCommunity.keys()).sort();
      for (const candidate of candidates) {
        if (candidate === current) continue;
        const score =
          (weightsByCommunity.get(candidate) ?? 0) - ((totalDegree.get(candidate) ?? 0) * k) / m2;
        if (
          score > bestScore + 1e-12 ||
          (Math.abs(score - bestScore) <= 1e-12 && candidate < bestCommunity)
        ) {
          bestScore = score;
          bestCommunity = candidate;
        }
      }
      // Only move when the selected community actually improves modularity.
      const currentScore = (weightsByCommunity.get(current) ?? 0) - ((totalDegree.get(current) ?? 0) * k) / m2;
      if (bestCommunity !== current && bestScore > currentScore + 1e-12) {
        community.set(id, bestCommunity);
        moved = true;
      } else {
        bestCommunity = current;
      }
      totalDegree.set(bestCommunity, (totalDegree.get(bestCommunity) ?? 0) + k);
    }
    if (!moved) break;
  }
  const groups = new Map<string, string[]>();
  for (const id of nodeIds) {
    const comm = community.get(id)!;
    const list = groups.get(comm);
    if (list) list.push(id);
    else groups.set(comm, [id]);
  }
  const sortedGroups = Array.from(groups.values())
    .map((members) => members.sort())
    .sort((a, b) => a[0].localeCompare(b[0]));
  const result = new Map<string, string[]>();
  sortedGroups.forEach((members, index) => result.set(`community:${index + 1}`, members));
  return result;
}

export function aggregateByCommunities(data: GraphResponse): GraphResponse {
  const groups = new Map<string, { members: GraphNode[]; cluster: GraphNode | null }>();
  const byId = new Map(data.nodes.map((node) => [node.id, node]));
  const communities = louvainCommunities(data);
  let multiIndex = 0;
  for (const [, memberIds] of communities.entries()) {
    const members = memberIds.map((id) => byId.get(id)).filter((node): node is GraphNode => Boolean(node));
    if (members.length < 2) continue;
    multiIndex += 1;
    const cluster = clusterFromMembers(
      `community:${multiIndex}`,
      `Сообщество ${multiIndex}`,
      `Связная группа из ${members.length} объектов (Louvain, модульность связей)`,
      members,
      'community',
    );
    for (const member of members) groups.set(member.id, { members, cluster });
  }
  return remapGraph(data, groups);
}

export function collapseLeafPages(data: GraphResponse): GraphResponse {
  const degree = new Map<string, number>();
  const adjacency = new Map<string, string[]>();
  for (const edge of data.edges) {
    // Structural PAGE→DOMAIN membership is scaffolding, not a content relation:
    // ignore it so genuinely peripheral pages still count as leaves.
    if (edge.type === 'SAME_DOMAIN') continue;
    degree.set(edge.from_node_id, (degree.get(edge.from_node_id) ?? 0) + 1);
    degree.set(edge.to_node_id, (degree.get(edge.to_node_id) ?? 0) + 1);
    const from = adjacency.get(edge.from_node_id);
    if (from) from.push(edge.to_node_id);
    else adjacency.set(edge.from_node_id, [edge.to_node_id]);
    const to = adjacency.get(edge.to_node_id);
    if (to) to.push(edge.from_node_id);
    else adjacency.set(edge.to_node_id, [edge.from_node_id]);
  }
  const groups = new Map<string, { members: GraphNode[]; cluster: GraphNode | null }>();
  const leavesByNeighbor = new Map<string, GraphNode[]>();
  const isolated: GraphNode[] = [];
  for (const node of data.nodes) {
    if (node.type !== 'PAGE') continue;
    const deg = degree.get(node.id) ?? 0;
    if (deg > 1) continue;
    const neighbors = Array.from(new Set(adjacency.get(node.id) ?? [])).filter((id) => id !== node.id);
    if (neighbors.length === 1) {
      const parent = neighbors[0];
      const list = leavesByNeighbor.get(parent);
      if (list) list.push(node);
      else leavesByNeighbor.set(parent, [node]);
    } else if (neighbors.length === 0) {
      isolated.push(node);
    }
  }
  const byId = new Map(data.nodes.map((node) => [node.id, node]));
  const makeCluster = (key: string, title: string, members: GraphNode[], extra: Record<string, unknown>) => {
    const cluster = clusterFromMembers(key, title, `Свёрнутые листья-страницы (${members.length})`, members, 'leaves', extra);
    for (const member of members) groups.set(member.id, { members, cluster });
  };
  for (const [parentId, members] of leavesByNeighbor.entries()) {
    if (members.length < 2) continue;
    const parent = byId.get(parentId);
    makeCluster(
      `leaves:${parentId}`,
      `Листья · ${parent ? parent.title.slice(0, 32) : parentId.slice(0, 8)}`,
      members,
      { parent_node_id: parentId, domain: parent?.domain ?? null },
    );
  }
  if (isolated.length >= 2) {
    makeCluster('leaves:isolated', 'Изолированные страницы', isolated, { parent_node_id: null });
  }
  return remapGraph(data, groups);
}

export function applyComparisonOverlay(data: GraphResponse, comparison: CompareResponse): GraphResponse {
  if (comparison.workspace_id !== data.workspace?.id && data.mode === 'local') return data;
  const nodes: GraphNode[] = data.nodes.map((node) => ({ ...node, meta: { ...(node.meta ?? {}) } }));
  const edges: GraphEdge[] = data.edges.map((edge) => ({ ...edge, meta: { ...(edge.meta ?? {}) } }));
  const nodeById = new Map(nodes.map((node) => [node.id, node]));
  const markNode = (nodeId: string, status: string) => {
    const node = nodeById.get(nodeId);
    if (node) node.meta.compare_status = status;
  };
  const ensureGhost = (nodeId: string, title: string | null, url: string | null, status: string) => {
    if (nodeById.has(nodeId)) {
      markNode(nodeId, status);
      return nodeById.get(nodeId)!;
    }
    const ghost: GraphNode = {
      id: nodeId,
      type: 'PAGE',
      canonical_key: url ?? nodeId,
      title: title || url || 'Недоступная страница',
      url,
      domain: null,
      description: null,
      source_id: null,
      confidence: 0.5,
      verification_status: 'unverified',
      is_demo: false,
      meta: { compare_status: status, ghost: true },
      discovered_at: null,
      updated_at: null,
      degree: 0,
    };
    nodes.push(ghost);
    nodeById.set(nodeId, ghost);
    return ghost;
  };
  for (const item of comparison.pages.added) ensureGhost(item.node_id, item.title, item.url, 'added');
  for (const item of comparison.pages.changed) markNode(item.node_id, 'changed');
  for (const item of comparison.pages.removed) ensureGhost(item.node_id, item.title, item.url, 'removed');
  for (const item of comparison.pages.unchanged) markNode(item.node_id, 'unchanged');
  for (const item of comparison.pages.not_checked) markNode(item.node_id, 'not_checked');

  const findEdgeForLink = (sourceId: string, targetUrl: string, targetNodeId: string | null) => {
    return edges.find(
      (edge) =>
        edge.from_node_id === sourceId &&
        edge.type === 'LINKS_TO' &&
        ((targetNodeId && edge.to_node_id === targetNodeId) ||
          nodeById.get(edge.to_node_id)?.url === targetUrl ||
          nodeById.get(edge.to_node_id)?.canonical_key === targetUrl),
    );
  };
  for (const link of comparison.links.added) {
    const existing = findEdgeForLink(link.source_node_id, link.target_url, link.target_node_id);
    if (existing) {
      existing.meta.compare_status = 'added';
    } else if (nodeById.has(link.source_node_id)) {
      const target = ensureGhost(
        link.target_node_id ?? `compare:${link.target_url}`,
        link.target_url,
        link.target_url,
        'added',
      );
      const ghostEdge: GraphEdge = {
        id: `compare-link:${link.source_node_id}:${link.target_url}`,
        source: link.source_node_id,
        target: target.id,
        from_node_id: link.source_node_id,
        to_node_id: target.id,
        type: 'LINKS_TO',
        style: 'link',
        is_real_link: true,
        evidence_url: link.source_url,
        evidence_snippet: link.anchor,
        detection_method: 'html_anchor',
        discovered_at: null,
        confidence: 1,
        verification_status: 'confirmed',
        workspace_id: comparison.workspace_id,
        meta: { compare_status: 'added', ghost: true },
      };
      edges.push(ghostEdge);
    }
  }
  for (const link of comparison.links.removed) {
    const existing = findEdgeForLink(link.source_node_id, link.target_url, link.target_node_id);
    if (existing) {
      existing.meta.compare_status = 'removed';
    } else if (nodeById.has(link.source_node_id)) {
      const target = ensureGhost(
        link.target_node_id ?? `compare:${link.target_url}`,
        link.target_url,
        link.target_url,
        'removed',
      );
      edges.push({
        id: `compare-link-removed:${link.source_node_id}:${link.target_url}`,
        source: link.source_node_id,
        target: target.id,
        from_node_id: link.source_node_id,
        to_node_id: target.id,
        type: 'LINKS_TO',
        style: 'link',
        is_real_link: true,
        evidence_url: link.source_url,
        evidence_snippet: link.anchor,
        detection_method: 'html_anchor',
        discovered_at: null,
        confidence: 1,
        verification_status: 'unverified',
        workspace_id: comparison.workspace_id,
        meta: { compare_status: 'removed', ghost: true },
      });
    }
  }
  recalcDegrees(nodes, edges);
  return { ...data, nodes, edges };
}

export function computeMapGraph(
  data: GraphResponse,
  view: MapViewMode,
  comparison: CompareResponse | null,
): GraphResponse {
  let result = data;
  if (view === 'aggregate') result = aggregateByDomain(result);
  else if (view === 'communities') result = aggregateByCommunities(result);
  else if (view === 'leaves') result = collapseLeafPages(result);
  if (comparison) result = applyComparisonOverlay(result, comparison);
  return result;
}

/** Ids of map nodes matching a highlight query (titles, descriptions, URLs). */
export function matchHighlightNodes(data: GraphResponse | null, query: string): Set<string> {
  const normalized = query.trim().toLowerCase();
  const matches = new Set<string>();
  if (!data || !normalized) return matches;
  for (const node of data.nodes) {
    let haystack = `${node.title} ${node.description ?? ''} ${node.url ?? ''} ${node.domain ?? ''} ${node.canonical_key}`;
    const members = node.meta?.members;
    if (Array.isArray(members)) {
      haystack += ` ${members
        .map((member) =>
          member && typeof member === 'object' && 'title' in member
            ? String((member as { title?: unknown }).title ?? '')
            : '',
        )
        .join(' ')}`;
    }
    if (haystack.toLowerCase().includes(normalized)) matches.add(node.id);
  }
  return matches;
}

export function mapViewLabel(view: MapViewMode): string {
  const labels: Record<MapViewMode, string> = {
    normal: 'Обычный лист',
    aggregate: 'Агрегация по доменам',
    communities: 'Сообщества (Louvain)',
    leaves: 'Свернуть листья-страницы',
    degree: 'Степень узлов',
  };
  return labels[view];
}

export function compareStatusMeta(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}

/** Stable ordering of synthetic cluster participants for tests/UI. */
export function clusterMemberTypes(cluster: GraphNode): NodeType[] {
  const counts = (cluster.meta?.type_counts ?? {}) as Record<string, number>;
  return Object.keys(counts).sort() as NodeType[];
}
