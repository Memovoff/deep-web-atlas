export type NodeType =
  | 'DOMAIN'
  | 'WEBSITE'
  | 'PAGE'
  | 'PROJECT'
  | 'ORGANIZATION'
  | 'COMMUNITY'
  | 'TOPIC'
  | 'PERSON'
  | 'CLUSTER';

export type EdgeType =
  | 'LINKS_TO'
  | 'SAME_DOMAIN'
  | 'MENTIONS'
  | 'ABOUT'
  | 'AUTHORED_BY'
  | 'REFERENCES'
  | 'RELATED_TO'
  | 'HYPOTHESIS';

export type VerificationStatus = 'confirmed' | 'unverified' | 'hypothesis' | 'rejected';
export type EdgeStyle = 'link' | 'structural' | 'semantic' | 'hypothesis';
export type JobStatus = 'queued' | 'running' | 'paused' | 'completed' | 'failed' | 'cancelled';
export type Mode = 'global' | 'local';
export type Theme = 'day' | 'night';

export interface AIStatus {
  configured: boolean;
  provider: string;
  model: string;
  api_key_env: string;
  notice: string;
}

export interface SystemInfo {
  app_name: string;
  version: string;
  environment: string;
  database: 'sqlite' | 'postgresql';
  ai: AIStatus;
  search: {
    configured: boolean;
    provider: string | null;
    api_key_env: string;
    notice: string;
  };
  limits: {
    max_depth: number;
    max_pages: number;
    max_pages_per_domain: number;
    default_depth: number;
    default_pages: number;
    default_pages_per_domain: number;
    default_request_delay_ms: number;
    min_request_delay_ms: number;
    max_request_delay_ms: number;
    max_redirects: number;
    max_response_bytes: number;
    max_links_per_page: number;
    graph_max_nodes: number;
    graph_max_edges: number;
  };
  crawler: {
    user_agent: string;
    robots_txt: string;
    mode: string;
    queue: string;
    redis: { enabled: boolean; connected: boolean; queue_length: number; role: string };
    cache_ttl_s: number;
    global_concurrency: number;
    blocked_targets: string[];
  };
  coverage_statement: string;
  demo_workspace_id: string;
  demo_disclaimer: string;
}

export interface WorkspaceStats {
  nodes: number;
  edges: number;
  sources: number;
  jobs: number;
  notes: number;
  collections: number;
}

export interface Workspace {
  id: string;
  title: string;
  query: string | null;
  description: string | null;
  seed_url: string | null;
  status: string;
  is_demo: boolean;
  tags: string[];
  created_at: string | null;
  updated_at: string | null;
  stats: WorkspaceStats;
  last_job: {
    id: string;
    status: JobStatus;
    pages_fetched: number;
    pages_failed: number;
    pages_skipped: number;
    max_pages: number;
    updated_at: string | null;
  } | null;
}

export interface GraphNode {
  id: string;
  type: NodeType;
  canonical_key: string;
  title: string;
  label?: string;
  url: string | null;
  domain: string | null;
  description: string | null;
  source_id: string | null;
  confidence: number;
  verification_status: VerificationStatus;
  is_demo: boolean;
  meta: Record<string, unknown>;
  discovered_at: string | null;
  updated_at: string | null;
  degree: number;
  role?: string | null;
  tags?: string[];
}

export interface EvidenceItem {
  edge_id: string;
  evidence_url: string;
  evidence_snippet: string | null;
  detection_method: string;
  verification_status: VerificationStatus;
  confidence: number;
  discovered_at: string | null;
  workspace_id?: string | null;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  from_node_id: string;
  to_node_id: string;
  type: EdgeType;
  style: EdgeStyle;
  is_real_link: boolean;
  evidence_url: string;
  evidence_snippet: string | null;
  detection_method: string;
  discovered_at: string | null;
  confidence: number;
  verification_status: VerificationStatus;
  workspace_id: string | null;
  is_demo?: boolean;
  meta: Record<string, unknown>;
  evidence_count?: number;
  edge_ids?: string[];
  evidence?: EvidenceItem[];
}

export interface GraphMeta {
  generated_at: string;
  matched_nodes: number;
  matched_edges: number;
  shown_nodes: number;
  shown_edges: number;
  truncated_nodes: boolean;
  truncated_edges: boolean;
  grouped_by_domain: boolean;
  limits: { nodes: number; edges: number };
  last_crawl_finished_at: string | null;
  coverage_statement: string;
  is_demo: boolean;
}

export interface GraphResponse {
  mode: Mode;
  workspace: { id: string; title: string; is_demo: boolean; tags: string[] } | null;
  nodes: GraphNode[];
  edges: GraphEdge[];
  meta: GraphMeta;
}

export interface Source {
  id: string;
  workspace_id: string | null;
  kind: string;
  url: string;
  title: string | null;
  status: string;
  http_status: number | null;
  content_type: string | null;
  retrieved_at: string | null;
  meta: Record<string, unknown>;
}

export interface Note {
  id: string;
  workspace_id?: string;
  node_id: string | null;
  node_title?: string | null;
  node_url?: string | null;
  body: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface CollectionItem {
  node_id: string;
  title: string;
  type: NodeType;
  url: string | null;
  is_demo: boolean;
  verification_status: VerificationStatus;
  note: string | null;
  added_at: string | null;
}

export interface Collection {
  id: string;
  workspace_id: string;
  name: string;
  description: string | null;
  is_default: boolean;
  created_at: string | null;
  updated_at: string | null;
  items: CollectionItem[];
}

export interface NodeDetailEdge extends GraphEdge {
  direction: 'incoming' | 'outgoing';
  other_node: {
    id: string;
    title: string;
    type: NodeType;
    url: string | null;
    is_demo: boolean;
    verification_status: VerificationStatus;
  } | null;
}

export interface PageInfo {
  requested_url: string;
  final_url: string;
  canonical_url: string | null;
  http_status: number | null;
  content_type: string | null;
  title: string | null;
  description: string | null;
  language: string | null;
  text_excerpt: string;
  word_count: number;
  outlinks_count: number;
  fetched_at: string | null;
  meta: Record<string, unknown>;
}

export interface NodeDetail {
  node: GraphNode;
  role: string | null;
  workspace: { id: string; title: string; is_demo: boolean } | null;
  page: PageInfo | null;
  sources: Source[];
  notes: Note[];
  memberships: { workspace_id: string; title: string; role: string; is_demo: boolean }[];
  collections: { id: string; name: string; is_default: boolean }[];
  edges: NodeDetailEdge[];
}

export interface EdgeDetail {
  edge: GraphEdge;
  from: GraphNode;
  to: GraphNode;
  workspace: { id: string; title: string; is_demo: boolean } | null;
  evidence: EvidenceItem[];
}

export interface SearchResult extends GraphNode {
  score: number;
  snippet: string;
}

export interface SearchResponse {
  query: string;
  mode: Mode;
  workspace_id: string | null;
  results: SearchResult[];
  count: number;
  notice: string;
}

export interface WebSearchResult {
  title: string;
  url: string;
  description: string;
  provider: string;
}

export interface WebSearchResponse {
  configured: boolean;
  provider: string | null;
  results: WebSearchResult[];
  cached?: boolean;
  notice: string;
}

export interface CrawlEvent {
  id: number;
  job_id: string;
  level: string;
  event_type: string;
  message: string;
  data: Record<string, unknown>;
  created_at: string | null;
}

export interface CrawlJob {
  id: string;
  workspace_id?: string;
  root_url: string;
  status: JobStatus;
  max_depth: number;
  max_pages: number;
  max_pages_per_domain: number;
  follow_external: boolean;
  request_delay_ms: number;
  pages_fetched: number;
  pages_failed: number;
  pages_skipped: number;
  nodes_discovered: number;
  error: string | null;
  config?: Record<string, unknown>;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
  queue?: string;
  stats?: Record<string, number>;
  events?: CrawlEvent[];
}

export interface CrawlCreate {
  url: string;
  max_depth: number;
  max_pages: number;
  max_pages_per_domain: number;
  follow_external: boolean;
  request_delay_ms: number;
}

export interface ManualNodeCreate {
  type: Exclude<NodeType, 'CLUSTER'>;
  title: string;
  url?: string | null;
  description?: string | null;
}

export interface ManualEdgeCreate {
  from_node_id: string;
  to_node_id: string;
  type: Exclude<EdgeType, 'LINKS_TO' | 'SAME_DOMAIN'>;
  evidence_url: string;
  evidence_snippet?: string | null;
  confidence?: number | null;
}

export interface AIAnalyzeResult {
  node_id: string;
  model: string;
  summary: string;
  key_points: string[];
  topics: string[];
  hypotheses: string[];
  saved_note_id: string | null;
  disclaimer: string;
}

export interface AIRelationSuggestion {
  candidate_id: string;
  candidate_title: string;
  candidate_type: NodeType;
  candidate_url: string | null;
  relation_type: string;
  proposed_edge_type: EdgeType;
  rationale: string;
  evidence_quote: string;
  evidence_url: string;
  confidence: number;
  verification_status: VerificationStatus;
  edge_id?: string;
  edge_created?: boolean;
}

export interface AIRelationsResult {
  node_id: string;
  model: string;
  applied?: boolean;
  applied_count?: number;
  created_count?: number;
  suggestions: AIRelationSuggestion[];
  rejected_count: number;
  notice: string;
  disclaimer: string;
}
