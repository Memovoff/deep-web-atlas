import type { GraphEdge } from '../api/types';

/** Graph edge key used by GraphCanvas; must stay in sync with buildAtlasGraph. */
export function edgeKey(edge: Pick<GraphEdge, 'from_node_id' | 'to_node_id' | 'type'>): string {
  return `${edge.from_node_id}→${edge.to_node_id}::${edge.type}`;
}

/** True for synthetic aggregate nodes produced by the "group by domain" view. */
export function isClusterId(id: string): boolean {
  return id.startsWith('cluster:');
}
