import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import { MemoryRouter } from 'react-router-dom';
import App from './App';
import { AtlasProvider } from './state/AtlasContext';
import type {
  CompareResponse,
  CrawlJob,
  CrawlSchedule,
  EdgeDetail,
  EdgeReviewEvent,
  GraphEdge,
  GraphNode,
  GraphResponse,
  NodeDetail,
  PageSnapshot,
  ReviewQueueItem,
  SystemInfo,
  VerificationStatus,
  Workspace,
} from './api/types';

vi.mock('./components/GraphCanvas', () => ({
  GraphCanvas: () => <div data-testid="graph-canvas" />,
}));

// ---------------------------------------------------------------- fixtures
const ISO = '2026-12-20T10:00:00Z';

const systemFixture: SystemInfo = {
  app_name: 'DEEP WEB ATLAS',
  version: '0.1.1',
  environment: 'test',
  database: 'sqlite',
  health: {
    status: 'healthy',
    components: {
      backend: { status: 'healthy' },
      database: { status: 'healthy', engine: 'sqlite' },
      redis: {
        status: 'disabled',
        enabled: true,
        connected: false,
        queue_length: 0,
        processing_length: 0,
        error: null,
        optional_in_local_mode: true,
      },
      worker: {
        status: 'healthy',
        mode: 'inline',
        detail: 'Встроенный обработчик работает в процессе API',
        last_heartbeat_at: null,
        heartbeat_age_s: null,
      },
      scheduler: { status: 'healthy', enabled: true, due: 0 },
    },
    active_jobs: 0,
    due_schedules: 0,
  },
  worker: {
    status: 'healthy',
    mode: 'inline',
    detail: 'Встроенный обработчик работает в процессе API',
    last_heartbeat_at: null,
    heartbeat_age_s: null,
  },
  scheduler: { status: 'healthy', enabled: true, due: 0 },
  metrics: {
    counters: {
      pages_fetched_total: 5,
      pages_failed_total: 1,
      not_modified_total: 2,
      pages_changed_total: 1,
      snapshots_created_total: 7,
      crawls_finished_total: 2,
      http_4xx_total: 0,
      http_5xx_total: 0,
      timeouts_total: 0,
      robots_failures_total: 0,
      nodes_created_total: 4,
      edges_created_total: 4,
      conditional_requests_total: 3,
    },
    gauges: {},
    crawl_duration_ms_avg: 123.4,
  },
  ai: {
    configured: false,
    provider: 'openai_compatible',
    model: '',
    api_key_env: 'OPENAI_API_KEY',
    notice: 'AI-анализ необязателен и сейчас выключен: базовые функции работают без ключа.',
  },
  search: {
    configured: false,
    provider: null,
    api_key_env: 'SEARCH_API_KEY',
    notice: 'Веб-поиск не настроен.',
  },
  limits: {
    max_depth: 3,
    max_pages: 50,
    max_pages_per_domain: 20,
    default_depth: 1,
    default_pages: 12,
    default_pages_per_domain: 8,
    default_request_delay_ms: 750,
    min_request_delay_ms: 250,
    max_request_delay_ms: 10000,
    max_redirects: 5,
    max_response_bytes: 1500000,
    max_links_per_page: 60,
    graph_max_nodes: 600,
    graph_max_edges: 1200,
    scheduler_min_interval_minutes: 15,
    scheduler_max_interval_minutes: 43200,
    snapshot_text_max_chars: 4000,
  },
  crawler: {
    user_agent: 'DeepWebAtlasBot/0.1 (+local-research; respects robots.txt)',
    robots_txt: 'enforced',
    mode: 'inline',
    queue: 'in-process',
    redis: { enabled: true, connected: false, queue_length: 0, role: 'crawl queue + cache' },
    cache_ttl_s: 300,
    global_concurrency: 2,
    blocked_targets: ['localhost', 'private IPv4/IPv6', 'cloud metadata endpoints'],
  },
  coverage_statement:
    'Атлас отражает только то, что вы сохранили и проверили. Это не зеркало интернета и не поисковая система.',
  demo_workspace_id: 'demo-atlas-workspace',
  demo_disclaimer: 'Демо-набор синтетический: домены .example и совпадения случайны.',
};

function makeWorkspace(overrides: Partial<Workspace>): Workspace {
  return {
    id: 'ws-1',
    title: 'Климатические данные',
    query: 'Где открытые данные о климате?',
    description: null,
    seed_url: 'https://data.example/climate',
    status: 'active',
    is_demo: false,
    role: 'owner',
    tags: [],
    created_at: ISO,
    updated_at: ISO,
    stats: { nodes: 4, edges: 4, sources: 4, jobs: 0, notes: 0, collections: 1 },
    last_job: null,
    ...overrides,
  };
}

const ownWorkspace = makeWorkspace({});
const demoWorkspace = makeWorkspace({
  id: 'demo-atlas-workspace',
  title: 'Демо: публичный веб',
  query: null,
  description: 'Синтетический ознакомительный набор.',
  seed_url: null,
  is_demo: true,
  stats: { nodes: 4, edges: 4, sources: 4, jobs: 0, notes: 0, collections: 1 },
});

function baseNodes(isDemo: boolean): GraphNode[] {
  const demo = { is_demo: isDemo };
  return [
    {
      id: 'page-climate',
      type: 'PAGE',
      canonical_key: 'https://data.example/climate',
      title: 'Публичный реестр климатических данных',
      url: 'https://data.example/climate',
      domain: 'data.example',
      description: 'Набор открытых наблюдений за температурой и осадками.',
      source_id: 'src-1',
      confidence: 1,
      verification_status: 'confirmed',
      meta: { crawled: true, site_name: 'Открытые данные' },
      discovered_at: ISO,
      updated_at: ISO,
      degree: 3,
      ...demo,
    },
    {
      id: 'page-report',
      type: 'PAGE',
      canonical_key: 'https://data.example/climate/methods',
      title: 'Методика измерений',
      url: 'https://data.example/climate/methods',
      domain: 'data.example',
      description: null,
      source_id: 'src-2',
      confidence: 1,
      verification_status: 'confirmed',
      meta: { crawled: true },
      discovered_at: ISO,
      updated_at: ISO,
      degree: 2,
      ...demo,
    },
    {
      id: 'domain-data',
      type: 'DOMAIN',
      canonical_key: 'domain:data.example',
      title: 'data.example',
      url: 'https://data.example/',
      domain: 'data.example',
      description: 'Домен data.example',
      source_id: null,
      confidence: 1,
      verification_status: 'confirmed',
      meta: {},
      discovered_at: ISO,
      updated_at: ISO,
      degree: 1,
      ...demo,
    },
    {
      id: 'topic-open',
      type: 'TOPIC',
      canonical_key: 'topic:открытые данные',
      title: 'Открытые данные',
      url: null,
      domain: null,
      description: 'Тема о доступных датасетах и их лицензиях.',
      source_id: null,
      confidence: 0.7,
      verification_status: 'unverified',
      meta: { manual: true },
      discovered_at: ISO,
      updated_at: ISO,
      degree: 2,
      ...demo,
    },
  ];
}

function baseEdges(workspaceId: string, isDemo: boolean): GraphEdge[] {
  return [
    {
      id: 'e-same',
      source: 'page-climate',
      target: 'domain-data',
      from_node_id: 'page-climate',
      to_node_id: 'domain-data',
      type: 'SAME_DOMAIN',
      style: 'structural',
      is_real_link: false,
      evidence_url: 'https://data.example/climate',
      evidence_snippet: 'Домен страницы: data.example',
      detection_method: 'structural',
      discovered_at: ISO,
      confidence: 1,
      verification_status: 'confirmed',
      workspace_id: workspaceId,
      is_demo: isDemo,
      meta: { demo: isDemo },
    },
    {
      id: 'e-link',
      source: 'page-climate',
      target: 'page-report',
      from_node_id: 'page-climate',
      to_node_id: 'page-report',
      type: 'LINKS_TO',
      style: 'link',
      is_real_link: true,
      evidence_url: 'https://data.example/climate',
      evidence_snippet: 'Полная методика измерений опубликована в отдельном документе.',
      detection_method: 'html_anchor',
      discovered_at: ISO,
      confidence: 1,
      verification_status: 'unverified',
      workspace_id: workspaceId,
      is_demo: isDemo,
      meta: { demo: isDemo },
    },
    {
      id: 'e-mention',
      source: 'page-climate',
      target: 'topic-open',
      from_node_id: 'page-climate',
      to_node_id: 'topic-open',
      type: 'MENTIONS',
      style: 'semantic',
      is_real_link: false,
      evidence_url: 'https://data.example/climate#about',
      evidence_snippet: 'Реестр собран в рамках инициативы открытых данных.',
      detection_method: 'manual',
      discovered_at: ISO,
      confidence: 0.7,
      verification_status: 'unverified',
      workspace_id: workspaceId,
      is_demo: isDemo,
      meta: { demo: isDemo },
    },
    {
      id: 'e-hyp',
      source: 'topic-open',
      target: 'page-report',
      from_node_id: 'topic-open',
      to_node_id: 'page-report',
      type: 'HYPOTHESIS',
      style: 'hypothesis',
      is_real_link: false,
      evidence_url: 'https://data.example/notes',
      evidence_snippet: 'Предположение: методика опирается на открытые стандарты.',
      detection_method: 'manual',
      discovered_at: ISO,
      confidence: 0.35,
      verification_status: 'hypothesis',
      workspace_id: workspaceId,
      is_demo: isDemo,
      meta: { demo: isDemo },
    },
  ];
}

function makeJob(overrides: Partial<CrawlJob> & Pick<CrawlJob, 'id'>): CrawlJob {
  return {
    workspace_id: 'ws-1',
    root_url: 'https://data.example/climate',
    status: 'completed',
    max_depth: 1,
    max_pages: 12,
    max_pages_per_domain: 8,
    follow_external: true,
    request_delay_ms: 750,
    pages_fetched: 3,
    pages_failed: 0,
    pages_skipped: 0,
    pages_not_modified: 0,
    pages_changed: 0,
    pages_removed: 0,
    nodes_discovered: 3,
    error: null,
    created_at: ISO,
    started_at: ISO,
    finished_at: ISO,
    updated_at: ISO,
    queue: 'in-process',
    ...overrides,
  };
}

function snapshotFixture(overrides: Partial<PageSnapshot> & Pick<PageSnapshot, 'id'>): PageSnapshot {
  return {
    workspace_id: 'ws-1',
    node_id: 'page-climate',
    crawl_job_id: 'job-old',
    crawl_task_id: `task-${overrides.id}`,
    source_id: 'src-1',
    outcome: 'fetched',
    availability_status: 'available',
    freshness_status: 'current',
    error_code: null,
    requested_url: 'https://data.example/climate',
    final_url: 'https://data.example/climate',
    canonical_url: null,
    fetched_at: ISO,
    http_status: 200,
    content_type: 'text/html; charset=utf-8',
    title: 'Публичный реестр климатических данных',
    description: 'Набор открытых наблюдений за температурой и осадками.',
    language: 'ru',
    content_hash: 'hash-climate-v1',
    word_count: 14,
    etag: '"v1"',
    last_modified: null,
    meta: {},
    created_at: ISO,
    links_count: 2,
    ...overrides,
  };
}

const historyFixtures: Record<string, PageSnapshot[]> = {
  'page-climate': [
    snapshotFixture({
      id: 'snap-500',
      outcome: 'error',
      availability_status: 'temporary_error',
      freshness_status: 'stale',
      error_code: 'http_503',
      http_status: 503,
      fetched_at: '2026-12-23T10:00:00Z',
      content_hash: null,
      word_count: 0,
      links_count: 0,
      meta: { task_outcome: 'error', content_changed: false },
    }),
    snapshotFixture({
      id: 'snap-304',
      outcome: 'not_modified',
      availability_status: 'not_modified',
      freshness_status: 'current',
      http_status: 304,
      fetched_at: '2026-12-22T10:00:00Z',
      meta: { content_changed: true, not_modified: true, task_outcome: 'fetched' },
    }),
  ],
};

const snapshotDetails: Record<string, PageSnapshot> = {
  'snap-304': {
    ...historyFixtures['page-climate'][1],
    text_excerpt: 'Текст из прошлого успешного снимка: реестр климатических наблюдений.',
    links: [
      {
        id: 'link-1',
        normalized_url: 'https://data.example/climate/methods',
        target_node_id: 'page-report',
        target_title: 'Методика измерений',
        anchor: 'методика',
        is_external: false,
        meta: {},
      },
    ],
  },
};

function reviewFixtures(): ReviewQueueItem[] {
  const edges = baseEdges('ws-1', false);
  const nodes = baseNodes(false);
  const mention = edges.find((item) => item.id === 'e-mention')!;
  const hypothesis = edges.find((item) => item.id === 'e-hyp')!;
  const nodeCard = (id: string) => {
    const found = nodes.find((item) => item.id === id)!;
    return { id: found.id, title: found.title, type: found.type, url: found.url };
  };
  const build = (
    edgeItem: GraphEdge,
    extra: Partial<ReviewQueueItem>,
  ): ReviewQueueItem => ({
    edge: edgeItem,
    edge_id: edgeItem.id,
    from_node: nodeCard(edgeItem.from_node_id),
    to_node: nodeCard(edgeItem.to_node_id),
    from_title: nodeCard(edgeItem.from_node_id).title,
    to_title: nodeCard(edgeItem.to_node_id).title,
    stale_observation: false,
    stale_reason: null,
    observation: null,
    evidence_quality: 'complete',
    has_evidence: Boolean(edgeItem.evidence_snippet),
    last_review_event: null,
    ...extra,
  });
  return [
    build(mention, {
      stale_observation: true,
      stale_reason: 'source_content_changed',
      observation: {
        snapshot_id: 'snap-304',
        fetched_at: '2026-12-22T10:00:00Z',
        outcome: 'not_modified',
        availability_status: 'not_modified',
        freshness_status: 'current',
        content_changed: true,
      },
    }),
    build(hypothesis, { evidence_quality: 'hypothesis' }),
  ];
}

function compareSide(nodeId: string, snapshotId: string, extra: Record<string, unknown> = {}) {
  const node = baseNodes(false).find((item) => item.id === nodeId);
  return {
    node_id: nodeId,
    node_url: node?.url ?? `https://data.example/${nodeId}`,
    node_title: node?.title ?? nodeId,
    snapshot_id: snapshotId,
    crawl_job_id: 'job-head',
    title: node?.title ?? nodeId,
    description: node?.description ?? null,
    url: node?.url ?? `https://data.example/${nodeId}`,
    requested_url: node?.url ?? `https://data.example/${nodeId}`,
    canonical_url: null,
    http_status: 200,
    content_type: 'text/html',
    language: 'ru',
    content_hash: `hash-${snapshotId}`,
    word_count: 14,
    fetched_at: ISO,
    etag: null,
    last_modified: null,
    outcome: 'fetched',
    availability_status: 'available',
    freshness_status: 'current',
    error_code: null,
    ...extra,
  };
}

function compareFixture(baseId: string, headId: string): CompareResponse {
  const baseJob = { ...makeJob({ id: baseId }), snapshot_count: 4, partial: false };
  const headJob = {
    ...makeJob({
      id: headId,
      pages_failed: 1,
      pages_skipped: 1,
    }),
    snapshot_count: 5,
    partial: true,
  };
  const oldSide = compareSide('page-climate', 'snap-old', { title: 'Старый заголовок' });
  const newSide = compareSide('page-climate', 'snap-new', { content_hash: 'hash-new' });
  const addedSide = compareSide('page-new', 'snap-added', {
    title: 'Новая страница',
    url: 'https://data.example/new',
  });
  const removedBase = compareSide('page-report', 'snap-old-report');
  const notCheckedBase = compareSide('topic-open', 'snap-topic');
  return {
    workspace_id: 'ws-1',
    base_job: baseJob as CompareResponse['base_job'],
    head_job: headJob as CompareResponse['head_job'],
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
          node_id: 'page-new',
          url: 'https://data.example/new',
          title: 'Новая страница',
          node: addedSide,
          reason: 'not_successfully_observed_in_base',
        },
      ],
      changed: [
        {
          node_id: 'page-climate',
          url: 'https://data.example/climate',
          node: newSide,
          content_changed: true,
          changed_fields: ['content_hash', 'title'],
          old: oldSide,
          new: newSide,
          reason: 'page_changed_between_crawls',
        },
      ],
      removed: [
        {
          node_id: 'page-report',
          url: 'https://data.example/climate/methods',
          title: 'Методика измерений',
          node: removedBase,
          base: removedBase,
          head_http_status: 404,
          availability_status: 'not_found',
          snapshot_id: 'snap-gone',
          confirmed: true,
          reason: 'http_404',
        },
      ],
      unchanged: [
        {
          node_id: 'domain-data',
          url: 'https://data.example/',
          title: 'data.example',
          content_hash: 'hash-unchanged',
          base_snapshot_id: 'snap-domain-old',
          head_snapshot_id: 'snap-domain-new',
          fetched_at: ISO,
        },
      ],
      not_checked: [
        {
          node_id: 'topic-open',
          url: 'https://data.example/topic',
          title: 'Открытые данные',
          base: notCheckedBase,
          head: compareSide('topic-open', 'snap-topic-head', {
            outcome: 'error',
            availability_status: 'temporary_error',
            freshness_status: 'stale',
            http_status: 503,
            error_code: 'http_503',
          }),
          status: 'unavailable',
          reason: 'check_failed_not_removed',
          detail: 'http_503',
        },
      ],
    },
    links: {
      added: [
        {
          source_node_id: 'page-climate',
          source_title: 'Публичный реестр климатических данных',
          source_url: 'https://data.example/climate',
          target_url: 'https://data.example/new',
          target_node_id: 'page-new',
          anchor: 'новая страница реестра',
          is_external: false,
          snapshot_id: 'snap-new',
        },
      ],
      removed: [
        {
          source_node_id: 'page-climate',
          source_title: 'Публичный реестр климатических данных',
          source_url: 'https://data.example/climate',
          target_url: 'https://data.example/old',
          target_node_id: null,
          anchor: null,
          is_external: false,
          snapshot_id: 'snap-old',
          reason: 'link_absent_in_head_successful_page',
        },
      ],
      sources_not_compared: [],
    },
    coverage: {
      base_partial: false,
      head_partial: true,
      notes: ['Проверяемый обход частичный: страницы без успешной проверки не считаются удалёнными.'],
    },
    meta: {
      generated_at: ISO,
      content_hash_based: true,
      removal_policy: 'only_direct_http_404_or_410',
    },
  };
}

interface FakeWorkspaceContent {
  titleSuffix?: string;
  excerpt?: string;
}

interface FakeState {
  workspaces: Workspace[];
  edges: GraphEdge[];
  calls: { method: string; url: string; body?: unknown }[];
  jobStatus: 'running' | 'paused';
  workspaceContent: Record<string, FakeWorkspaceContent>;
  nodeDetailDelayMs: Record<string, number>;
  jobs: CrawlJob[];
  schedule: CrawlSchedule | null;
  reviewItems: ReviewQueueItem[];
  reviewBatches: { method: string; url: string; body?: unknown }[];
  compareRequests: string[];
  comparison: CompareResponse | null;
  snapshots: Record<string, PageSnapshot[]>;
  snapshotDetails: Record<string, PageSnapshot>;
  workspaceEdges: Record<string, GraphEdge[]>;
  reviewEvents: Record<string, EdgeReviewEvent[]>;
}

function createFakeApi(options?: {
  extraWorkspaces?: Workspace[];
  workspaceContent?: Record<string, FakeWorkspaceContent>;
  nodeDetailDelayMs?: Record<string, number>;
  jobs?: CrawlJob[];
  schedule?: CrawlSchedule | null;
  reviewItems?: ReviewQueueItem[];
  comparison?: CompareResponse | null;
}) {
  const state: FakeState = {
    workspaces: [ownWorkspace, demoWorkspace, ...(options?.extraWorkspaces ?? [])],
    edges: baseEdges('ws-1', false),
    calls: [],
    jobStatus: 'running',
    workspaceContent: options?.workspaceContent ?? {},
    nodeDetailDelayMs: options?.nodeDetailDelayMs ?? {},
    jobs: options?.jobs ?? [],
    schedule: options?.schedule ?? null,
    reviewItems: options?.reviewItems ?? reviewFixtures(),
    reviewBatches: [],
    compareRequests: [],
    comparison: options?.comparison ?? null,
    snapshots: historyFixtures,
    snapshotDetails,
    workspaceEdges: {},
    reviewEvents: {},
  };

  const json = (body: unknown, status = 200) =>
    ({
      ok: status >= 200 && status < 300,
      status,
      text: async () => (body === undefined ? '' : JSON.stringify(body)),
    }) as unknown as Response;

  function edgesFor(workspaceId: string): GraphEdge[] {
    if (workspaceId === 'ws-1') return state.edges;
    const cached = state.workspaceEdges[workspaceId];
    if (cached) return cached;
    const created = baseEdges(workspaceId, workspaceId === 'demo-atlas-workspace');
    state.workspaceEdges[workspaceId] = created;
    return created;
  }

  function graphFor(params: URLSearchParams): GraphResponse {
    const mode = params.get('mode') ?? 'global';
    const workspaceId = params.get('workspace_id');
    const isDemo = mode === 'local' && workspaceId === 'demo-atlas-workspace';
    const ws = state.workspaces.find((item) => item.id === workspaceId);
    if (mode === 'local' && !ws) {
      return json({ detail: 'Исследование не найдено' }, 404) as unknown as GraphResponse;
    }
    const edgeWorkspaceId = mode === 'local' ? workspaceId ?? 'ws-1' : 'ws-1';
    let nodes = baseNodes(isDemo);
    let edges = edgesFor(edgeWorkspaceId).filter((edge) =>
      mode === 'local' ? edge.workspace_id === workspaceId : true,
    );
    const q = (params.get('q') ?? '').trim().toLowerCase();
    if (q) {
      nodes = nodes.filter((item) =>
        `${item.title} ${item.description ?? ''}`.toLowerCase().includes(q),
      );
      const ids = new Set(nodes.map((item) => item.id));
      edges = edges.filter((edge) => ids.has(edge.from_node_id) && ids.has(edge.to_node_id));
    }
    return {
      mode: mode as 'global' | 'local',
      workspace: ws ? { id: ws.id, title: ws.title, is_demo: ws.is_demo, tags: [] } : null,
      nodes,
      edges,
      meta: {
        generated_at: ISO,
        matched_nodes: nodes.length,
        matched_edges: edges.length,
        shown_nodes: nodes.length,
        shown_edges: edges.length,
        truncated_nodes: false,
        truncated_edges: false,
        grouped_by_domain: false,
        limits: { nodes: 600, edges: 1200 },
        last_crawl_finished_at: null,
        coverage_statement: systemFixture.coverage_statement,
        is_demo: isDemo,
      },
    };
  }

  function nodeDetail(id: string, workspaceId: string | null): NodeDetail | null {
    const isDemoWs = workspaceId === 'demo-atlas-workspace';
    const baseNode = baseNodes(isDemoWs).find((item) => item.id === id);
    if (!baseNode) return null;
    const content = workspaceId ? state.workspaceContent[workspaceId] : undefined;
    const node = content
      ? {
          ...baseNode,
          title: `${baseNode.title}${content.titleSuffix ?? ''}`,
          description: content.excerpt ?? baseNode.description,
        }
      : baseNode;
    const ws = state.workspaces.find((item) => item.id === workspaceId);
    const edges = (workspaceId ? edgesFor(workspaceId) : [])
      .filter((edge) => edge.workspace_id === workspaceId && (edge.from_node_id === id || edge.to_node_id === id))
      .map((edge) => {
        const otherId = edge.from_node_id === id ? edge.to_node_id : edge.from_node_id;
        const other = baseNodes(isDemoWs).find((item) => item.id === otherId);
        return {
          ...edge,
          direction: (edge.from_node_id === id ? 'outgoing' : 'incoming') as 'outgoing' | 'incoming',
          other_node: other
            ? {
                id: other.id,
                title: other.title,
                type: other.type,
                url: other.url,
                is_demo: other.is_demo,
                verification_status: other.verification_status,
              }
            : null,
        };
      });
    return {
      node,
      role: 'seed',
      workspace: ws ? { id: ws.id, title: ws.title, is_demo: ws.is_demo } : null,
      page:
        node.type === 'PAGE'
          ? {
              requested_url: node.url ?? '',
              final_url: node.url ?? '',
              canonical_url: null,
              http_status: 200,
              content_type: 'text/html; charset=utf-8',
              title: node.title,
              description: node.description,
              language: 'ru',
              text_excerpt:
                content?.excerpt ??
                'Реестр содержит открытые наблюдения за температурой и осадками. Данные доступны по лицензии, описанной в методике измерений.',
              word_count: 14,
              outlinks_count: 2,
              fetched_at: ISO,
              meta: {},
            }
          : null,
      sources: [
        {
          id: 'src-1',
          workspace_id: workspaceId,
          kind: 'crawl',
          url: node.url ?? 'https://data.example/climate',
          title: node.title,
          status: 'retrieved',
          http_status: 200,
          content_type: 'text/html',
          retrieved_at: ISO,
          meta: {},
        },
      ],
      notes: [],
      memberships: ws ? [{ workspace_id: ws.id, title: ws.title, role: 'seed', is_demo: ws.is_demo }] : [],
      collections: [],
      edges,
    };
  }

  function edgeDetail(id: string, workspaceId: string): EdgeDetail | null {
    const edge = edgesFor(workspaceId).find((item) => item.id === id);
    if (!edge || edge.workspace_id !== workspaceId) return null;
    const isDemoWs = edge.workspace_id === 'demo-atlas-workspace';
    const allNodes = baseNodes(isDemoWs);
    const ws = state.workspaces.find((item) => item.id === edge.workspace_id);
    const from = allNodes.find((item) => item.id === edge.from_node_id);
    const to = allNodes.find((item) => item.id === edge.to_node_id);
    if (!from || !to) return null;
    return {
      edge,
      from,
      to,
      workspace: ws ? { id: ws.id, title: ws.title, is_demo: ws.is_demo } : null,
      evidence: [
        {
          edge_id: edge.id,
          evidence_url: edge.evidence_url,
          evidence_snippet: edge.evidence_snippet,
          detection_method: edge.detection_method,
          verification_status: edge.verification_status,
          confidence: edge.confidence,
          discovered_at: edge.discovered_at,
        },
      ],
      review_events: state.reviewEvents[edge.id] ?? [],
    };
  }

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const method = (init?.method ?? 'GET').toUpperCase();
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    state.calls.push({ method, url: url.pathname + url.search, body });
    const path = url.pathname;

    if (method === 'GET' && path === '/api/auth/me') {
      return json({
        user: {
          id: 'user-1',
          email: 'tester@example.test',
          display_name: 'Test User',
          created_at: ISO,
          last_login_at: ISO,
        },
        csrf_token: 'csrf-test',
        session_expires_at: '2027-01-01T00:00:00Z',
        registration_enabled: true,
      });
    }
    if (method === 'POST' && path === '/api/auth/logout') return json(undefined, 204);
    if (method === 'GET' && path === '/api/system') return json(systemFixture);
    if (method === 'GET' && path === '/api/workspaces') return json(state.workspaces);
    if (method === 'POST' && path === '/api/workspaces') {
      const created = makeWorkspace({
        id: 'ws-new',
        title: (body as { title: string }).title,
        query: (body as { query?: string }).query ?? null,
        seed_url: null,
        stats: { nodes: 0, edges: 0, sources: 0, jobs: 0, notes: 0, collections: 1 },
      });
      state.workspaces = [created, ...state.workspaces];
      return json(created, 201);
    }
    if (method === 'GET' && path === '/api/graph') return json(graphFor(url.searchParams));
    if (method === 'GET' && path === '/api/search') {
      const q = (url.searchParams.get('q') ?? '').trim().toLowerCase();
      const mode = url.searchParams.get('mode') ?? 'global';
      const wsId = url.searchParams.get('workspace_id');
      const nodes = baseNodes(mode === 'local' && wsId === 'demo-atlas-workspace');
      const results = nodes
        .filter((item) => `${item.title} ${item.description ?? ''}`.toLowerCase().includes(q))
        .map((item) => ({ ...item, score: 1, snippet: item.description ?? item.title }));
      return json({
        query: q,
        mode,
        workspace_id: mode === 'local' ? wsId : null,
        results,
        count: results.length,
        notice: 'Поиск по сохранённому графу.',
      });
    }
    if (method === 'GET' && path === '/api/search/web') {
      return json({
        configured: false,
        provider: null,
        results: [],
        notice: 'Веб-поиск не настроен.',
      });
    }
    if (method === 'GET' && path === '/api/workspaces/ws-1/jobs') return json(state.jobs);
    if (method === 'GET' && path === '/api/workspaces/demo-atlas-workspace/jobs') return json([]);
    if (method === 'GET' && path === '/api/workspaces/ws-1/notes') return json([]);
    if (method === 'GET' && path === '/api/workspaces/demo-atlas-workspace/notes') return json([]);
    if (method === 'GET' && path === '/api/workspaces/ws-1/collections') {
      return json([
        {
          id: 'col-1',
          workspace_id: 'ws-1',
          name: 'Избранное',
          description: null,
          is_default: true,
          created_at: ISO,
          updated_at: ISO,
          items: [],
        },
      ]);
    }
    if (method === 'GET' && path === '/api/workspaces/demo-atlas-workspace/collections') {
      return json([]);
    }
    if (method === 'GET' && /^\/api\/workspaces\/[^/]+\/(jobs|notes|collections)$/.test(path)) {
      return json([]);
    }

    const scheduleMatch = /^\/api\/workspaces\/([^/]+)\/schedule$/.exec(path);
    if (scheduleMatch) {
      const wsId = decodeURIComponent(scheduleMatch[1]);
      if (method === 'GET') return json(state.schedule);
      if (method === 'PUT') {
        const payload = body as {
          enabled: boolean;
          root_url?: string;
          interval_minutes: number;
          timezone: string;
          max_depth: number;
          max_pages: number;
          max_pages_per_domain: number;
          follow_external: boolean;
          request_delay_ms: number;
        };
        const saved: CrawlSchedule = {
          id: 'sched-1',
          workspace_id: wsId,
          enabled: payload.enabled,
          status: payload.enabled ? 'active' : 'disabled',
          root_url: payload.root_url ?? 'https://data.example/climate',
          interval_minutes: payload.interval_minutes,
          timezone: payload.timezone,
          max_depth: payload.max_depth,
          max_pages: payload.max_pages,
          max_pages_per_domain: payload.max_pages_per_domain,
          follow_external: payload.follow_external,
          request_delay_ms: payload.request_delay_ms,
          next_run_at: '2026-12-31T10:00:00Z',
          last_run_at: state.schedule?.last_run_at ?? null,
          last_job_id: state.schedule?.last_job_id ?? null,
          last_error: null,
          created_at: ISO,
          updated_at: ISO,
        };
        state.schedule = saved;
        return json(saved);
      }
      if (method === 'DELETE') {
        state.schedule = null;
        return json(undefined, 204);
      }
    }
    if (method === 'POST' && /^\/api\/workspaces\/[^/]+\/schedule\/run-now$/.test(path)) {
      if (!state.schedule) return json({ detail: 'Сначала сохраните расписание' }, 422);
      const job = makeJob({
        id: 'job-sched',
        root_url: state.schedule.root_url,
        status: 'running',
        finished_at: null,
        config: { trigger: 'schedule_manual', schedule_id: state.schedule.id },
      });
      state.jobs = [job, ...state.jobs.filter((item) => item.id !== job.id)];
      state.schedule.last_run_at = ISO;
      state.schedule.last_job_id = job.id;
      return json(job, 201);
    }

    if (method === 'GET' && /^\/api\/nodes\/[^/]+\/history$/.test(path)) {
      const nodeMatchHist = /^\/api\/nodes\/([^/]+)\/history$/.exec(path)!;
      const nodeId = decodeURIComponent(nodeMatchHist[1]);
      const snapshots = state.snapshots[nodeId] ?? [];
      return json({
        workspace_id: url.searchParams.get('workspace_id'),
        node: baseNodes(false).find((item) => item.id === nodeId) ?? null,
        count: snapshots.length,
        snapshots,
      });
    }
    const snapshotMatch = /^\/api\/snapshots\/([^/]+)$/.exec(path);
    if (method === 'GET' && snapshotMatch) {
      const snapshotWorkspace = url.searchParams.get('workspace_id');
      if (!snapshotWorkspace) return json({ detail: 'Для снимка нужен workspace_id' }, 422);
      const snapshot = state.snapshotDetails[decodeURIComponent(snapshotMatch[1])];
      return snapshot && snapshot.workspace_id === snapshotWorkspace
        ? json(snapshot)
        : json({ detail: 'Снимок не найден' }, 404);
    }

    const reviewQueueMatch = /^\/api\/workspaces\/([^/]+)\/review-queue$/.exec(path);
    if (method === 'GET' && reviewQueueMatch) {
      const wsId = decodeURIComponent(reviewQueueMatch[1]);
      let items = state.reviewItems;
      if (url.searchParams.get('stale_only') === 'true') {
        items = items.filter((item) => item.stale_observation);
      }
      const hasEvidence = url.searchParams.get('has_evidence');
      if (hasEvidence === 'true') items = items.filter((item) => item.has_evidence);
      if (hasEvidence === 'false') items = items.filter((item) => !item.has_evidence);
      const type = url.searchParams.get('type');
      if (type) items = items.filter((item) => item.edge.type === type);
      return json({
        workspace_id: wsId,
        count: items.length,
        items,
        generated_at: ISO,
        filters: Object.fromEntries(url.searchParams.entries()),
      });
    }
    const reviewBatchMatch = /^\/api\/workspaces\/([^/]+)\/edges\/review-batch$/.exec(path);
    if (method === 'POST' && reviewBatchMatch) {
      const wsId = decodeURIComponent(reviewBatchMatch[1]);
      if (wsId === 'demo-atlas-workspace') {
        return json({ detail: 'Демо-исследование доступно только для просмотра.' }, 409);
      }
      const payload = body as {
        edge_ids: string[];
        status?: VerificationStatus;
        action?: 'confirm' | 'reject' | 'comment';
        comment?: string;
      };
      state.reviewBatches.push({ method, url: path, body: payload });
      const mapped =
        payload.action === 'confirm'
          ? 'confirmed'
          : payload.action === 'reject'
            ? 'rejected'
            : payload.status;
      const targetStatus: VerificationStatus | null =
        payload.action === 'comment' ? null : (mapped ?? payload.status ?? null);
      const updated: GraphEdge[] = [];
      const createdEvents: EdgeReviewEvent[] = [];
      for (const edgeId of payload.edge_ids) {
        const edge = edgesFor(wsId).find((item) => item.id === edgeId);
        if (!edge) return json({ detail: 'Некоторые связи не найдены' }, 404);
        const previous = edge.verification_status;
        if (targetStatus) edge.verification_status = targetStatus;
        updated.push(edge);
        const event: EdgeReviewEvent = {
          id: `evt-${edgeId}-${(state.reviewEvents[edgeId]?.length ?? 0) + 1}`,
          edge_id: edgeId,
          workspace_id: wsId,
          from_status: previous,
          to_status: targetStatus ?? previous,
          comment: payload.comment ?? null,
          action_type: targetStatus ? 'batch_status_change' : 'batch_comment',
          batch_id: 'batch-1',
          created_at: ISO,
        };
        state.reviewEvents[edgeId] = [...(state.reviewEvents[edgeId] ?? []), event];
        createdEvents.push(event);
        const item = state.reviewItems.find((candidate) => candidate.edge_id === edgeId);
        if (item) {
          item.last_review_event = event;
        }
      }
      return json({
        batch_id: 'batch-1',
        workspace_id: wsId,
        count: updated.length,
        status: targetStatus,
        comment: payload.comment ?? null,
        edges: updated,
        events: createdEvents,
      });
    }

    const compareMatch = /^\/api\/workspaces\/([^/]+)\/compare$/.exec(path);
    if (method === 'GET' && compareMatch) {
      const wsId = decodeURIComponent(compareMatch[1]);
      state.compareRequests.push(url.search);
      if (!state.comparison) return json({ detail: 'Нет данных для сравнения' }, 422);
      const baseId = url.searchParams.get('base_job_id') ?? state.comparison.base_job.id;
      const headId = url.searchParams.get('head_job_id') ?? state.comparison.head_job.id;
      return json({
        ...state.comparison,
        workspace_id: wsId,
        base_job: { ...state.comparison.base_job, id: baseId },
        head_job: { ...state.comparison.head_job, id: headId },
      });
    }

    const nodeMatch = /^\/api\/nodes\/([^/]+)$/.exec(path);
    if (method === 'GET' && nodeMatch) {
      const requestedWorkspace = url.searchParams.get('workspace_id');
      const delay = requestedWorkspace ? state.nodeDetailDelayMs[requestedWorkspace] : undefined;
      if (delay) {
        await new Promise((resolve) => window.setTimeout(resolve, delay));
      }
      const detail = nodeDetail(decodeURIComponent(nodeMatch[1]), requestedWorkspace);
      return detail ? json(detail) : json({ detail: 'Узел не найден' }, 404);
    }
    const edgeHistoryMatch = /^\/api\/edges\/([^/]+)\/review-history$/.exec(path);
    if (edgeHistoryMatch && method === 'GET') {
      const edgeWorkspaceId = url.searchParams.get('workspace_id');
      if (!edgeWorkspaceId) return json({ detail: 'Для связи нужен workspace_id' }, 422);
      const edge = edgesFor(edgeWorkspaceId).find(
        (item) => item.id === decodeURIComponent(edgeHistoryMatch[1]),
      );
      if (!edge || edge.workspace_id !== edgeWorkspaceId) {
        return json({ detail: 'Связь не найдена' }, 404);
      }
      return json({
        edge_id: edge.id,
        workspace_id: edgeWorkspaceId,
        events: state.reviewEvents[edge.id] ?? [],
      });
    }
    const edgeMatch = /^\/api\/edges\/([^/]+)$/.exec(path);
    if (edgeMatch && method === 'GET') {
      const edgeWorkspaceId = url.searchParams.get('workspace_id');
      if (!edgeWorkspaceId) return json({ detail: 'Для связи нужен workspace_id' }, 422);
      const detail = edgeDetail(decodeURIComponent(edgeMatch[1]), edgeWorkspaceId);
      return detail ? json(detail) : json({ detail: 'Связь не найдена' }, 404);
    }
    if (edgeMatch && method === 'PATCH') {
      const edgeWorkspaceId = url.searchParams.get('workspace_id');
      if (!edgeWorkspaceId) return json({ detail: 'Для связи нужен workspace_id' }, 422);
      const edge = edgesFor(edgeWorkspaceId).find(
        (item) => item.id === decodeURIComponent(edgeMatch[1]),
      );
      if (!edge || edge.workspace_id !== edgeWorkspaceId) {
        return json({ detail: 'Связь не найдена' }, 404);
      }
      if (edgeWorkspaceId === 'demo-atlas-workspace') {
        return json({ detail: 'Демо-исследование доступно только для просмотра.' }, 409);
      }
      const update = body as { verification_status: VerificationStatus; note?: string };
      const previous = edge.verification_status;
      edge.verification_status = update.verification_status;
      edge.meta = {
        ...edge.meta,
        verification_history: [
          ...((edge.meta.verification_history as unknown[] | undefined) ?? []),
          { from: previous, to: update.verification_status, at: ISO, note: update.note ?? null },
        ],
      };
      const event: EdgeReviewEvent = {
        id: `evt-${edge.id}-${(state.reviewEvents[edge.id]?.length ?? 0) + 1}`,
        edge_id: edge.id,
        workspace_id: edgeWorkspaceId,
        from_status: previous,
        to_status: update.verification_status,
        comment: update.note ?? null,
        action_type: 'status_change',
        batch_id: null,
        created_at: ISO,
      };
      state.reviewEvents[edge.id] = [...(state.reviewEvents[edge.id] ?? []), event];
      return json(edge);
    }

    if (method === 'POST' && path === '/api/workspaces/ws-1/crawl') {
      const payload = body as { url: string; max_depth: number; max_pages: number };
      const job = {
        id: 'job-1',
        workspace_id: 'ws-1',
        root_url: payload.url,
        status: state.jobStatus,
        max_depth: payload.max_depth,
        max_pages: payload.max_pages,
        max_pages_per_domain: 8,
        follow_external: true,
        request_delay_ms: 750,
        pages_fetched: 2,
        pages_failed: 0,
        pages_skipped: 0,
        nodes_discovered: 3,
        error: null,
        created_at: ISO,
        started_at: ISO,
        finished_at: null,
        updated_at: ISO,
        queue: 'in-process',
      };
      return json(job, 201);
    }
    if (method === 'GET' && path === '/api/crawl/jobs/job-1') {
      return json({
        id: 'job-1',
        workspace_id: 'ws-1',
        root_url: 'https://data.example/climate',
        status: state.jobStatus,
        max_depth: 1,
        max_pages: 12,
        max_pages_per_domain: 8,
        follow_external: true,
        request_delay_ms: 750,
        pages_fetched: 2,
        pages_failed: 0,
        pages_skipped: 0,
        nodes_discovered: 3,
        error: null,
        created_at: ISO,
        started_at: ISO,
        finished_at: null,
        updated_at: ISO,
        stats: { queued: 4, running: 1, fetched: 2, skipped: 0, error: 0, total: 7 },
        events: [
          {
            id: 1,
            job_id: 'job-1',
            level: 'info',
            event_type: 'job_started',
            message: 'Обход запущен.',
            data: {},
            created_at: ISO,
          },
        ],
      });
    }
    if (method === 'POST' && path === '/api/crawl/jobs/job-1/pause') {
      state.jobStatus = 'paused';
      return json({ id: 'job-1', root_url: 'https://data.example/climate', status: 'paused', queue: 'in-process' });
    }
    const rerunMatch = /^\/api\/crawl\/jobs\/([^/]+)\/rerun$/.exec(path);
    if (method === 'POST' && rerunMatch) {
      const sourceId = decodeURIComponent(rerunMatch[1]);
      const source = state.jobs.find((item) => item.id === sourceId) ?? makeJob({ id: sourceId });
      const payload = (body ?? {}) as {
        url?: string;
        urls?: string[];
        max_depth?: number;
        max_pages?: number;
        max_pages_per_domain?: number;
        follow_external?: boolean;
        request_delay_ms?: number;
      };
      const created = makeJob({
        id: `job-rerun-${state.jobs.length + 1}`,
        workspace_id: source.workspace_id ?? 'ws-1',
        root_url: payload.url ?? payload.urls?.[0] ?? source.root_url,
        status: 'running',
        max_depth: payload.max_depth ?? source.max_depth,
        max_pages: payload.max_pages ?? source.max_pages,
        max_pages_per_domain: payload.max_pages_per_domain ?? source.max_pages_per_domain,
        follow_external: payload.follow_external ?? source.follow_external,
        request_delay_ms: payload.request_delay_ms ?? source.request_delay_ms,
        finished_at: null,
        rerun_of: sourceId,
        config: { trigger: 'rerun', rerun_of: sourceId, urls: payload.urls },
      });
      state.jobs = [created, ...state.jobs.filter((item) => item.id !== created.id)];
      return json(created, 201);
    }
    const jobGetMatch = /^\/api\/crawl\/jobs\/([^/]+)$/.exec(path);
    if (method === 'GET' && jobGetMatch) {
      const jobId = decodeURIComponent(jobGetMatch[1]);
      const job = state.jobs.find((item) => item.id === jobId);
      return job ? json(job) : json({ detail: 'Задача обхода не найдена' }, 404);
    }

    return json({ detail: `Неизвестный маршрут в тесте: ${method} ${path}` }, 404);
  });

  vi.stubGlobal('fetch', fetchMock);
  return { state, fetchMock };
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AtlasProvider>
        <App />
      </AtlasProvider>
    </MemoryRouter>,
  );
}

function setViewport(width: number) {
  Object.defineProperty(window, 'innerWidth', { value: width, writable: true, configurable: true });
  window.dispatchEvent(new Event('resize'));
}

beforeEach(() => {
  setViewport(1440);
  window.localStorage.clear();
  document.documentElement.dataset.theme = 'day';
});

afterEach(() => {
  vi.unstubAllGlobals();
});

// ------------------------------------------------------------------- tests
describe('DEEP WEB ATLAS interface', () => {
  it('renders the global atlas with the research journal and empty dossier guidance', async () => {
    createFakeApi();
    renderAt('/');

    expect(await screen.findByRole('heading', { name: 'Глобальный атлас', level: 1 })).toBeInTheDocument();
    expect(screen.getByTestId('graph-canvas')).toBeInTheDocument();
    expect(screen.getByRole('complementary', { name: 'Журнал исследования' })).toBeInTheDocument();
    expect(screen.getByRole('complementary', { name: 'Досье объекта' })).toBeInTheDocument();

    // Freshness and counts come from the real graph payload, not static mock text.
    expect(await screen.findByText(/4 объекта · 4 связи/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Досье объекта' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Как читать связи' })).toBeInTheDocument();

    // Navigation list contains both workspaces with their kind labels.
    const journal = screen.getByRole('complementary', { name: 'Журнал исследования' });
    expect(await within(journal).findByText('Климатические данные')).toBeInTheDocument();
    expect(within(journal).getByText('Демо: публичный веб')).toBeInTheDocument();
    expect(within(journal).getAllByText('демо').length).toBeGreaterThan(0);
  });

  it('opens a node dossier from the accessible object list and verifies a real-link edge', async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    renderAt('/w/ws-1');

    expect(await screen.findByRole('heading', { name: 'Климатические данные', level: 1 })).toBeInTheDocument();
    expect(screen.getByRole('complementary', { name: 'Журнал исследования' })).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Слои' }));
    const objects = await screen.findByRole('heading', { name: 'Объекты на листе' });
    expect(objects).toBeInTheDocument();
    await user.click(
      await screen.findByRole('button', { name: /Публичный реестр климатических данных/ }),
    );

    const dossier = screen.getByRole('complementary', { name: 'Досье объекта' });
    expect(
      await within(dossier).findByRole('heading', { name: 'Публичный реестр климатических данных' }),
    ).toBeInTheDocument();
    expect(within(dossier).getByRole('heading', { name: 'Страница' })).toBeInTheDocument();
    expect(within(dossier).getByText(/Реестр содержит открытые наблюдения/)).toBeInTheDocument();
    expect(within(dossier).getByText('Реальная ссылка')).toBeInTheDocument();
    expect(within(dossier).getByText('Смысловая связь')).toBeInTheDocument();
    const link = within(dossier).getAllByRole('link')[0];
    expect(link).toHaveAttribute('href', 'https://data.example/climate');

    // Open the real-link edge from the grouped relations list.
    const relationRow = within(dossier).getByRole('button', { name: /Методика измерений/ });
    await user.click(relationRow);

    expect(await within(dossier).findByRole('heading', { name: 'Гиперссылка' })).toBeInTheDocument();
    expect(within(dossier).getByText('реальная гиперссылка')).toBeInTheDocument();
    expect(
      api.state.calls.some(
        (call) =>
          call.method === 'GET' && call.url === '/api/edges/e-link?workspace_id=ws-1',
      ),
    ).toBe(true);
    expect(within(dossier).getByText(/Полная методика измерений опубликована/)).toBeInTheDocument();
    const provenanceLink = within(dossier).getAllByRole('link', { name: /data\.example\/climate/ })[0];
    expect(provenanceLink).toHaveAttribute('href', 'https://data.example/climate');

    // Initially unverified; the current status button is pressed and disabled.
    const unverifiedButton = within(dossier).getByRole('button', { name: 'Не проверено' });
    expect(unverifiedButton).toHaveAttribute('aria-pressed', 'true');
    expect(unverifiedButton).toBeDisabled();

    // Human verification is PATCHed and re-fetched.
    await user.type(
      within(dossier).getByLabelText(/Комментарий к проверке/),
      'Ссылка видна в HTML',
    );
    await user.click(within(dossier).getByRole('button', { name: 'Подтверждено' }));

    await waitFor(() => {
      const patch = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.find(
        ([url, init]) =>
          String(url) === '/api/edges/e-link?workspace_id=ws-1' && init?.method === 'PATCH',
      );
      expect(patch).toBeTruthy();
      expect(JSON.parse(patch![1].body as string)).toEqual({
        verification_status: 'confirmed',
        note: 'Ссылка видна в HTML',
      });
    });

    await waitFor(() =>
      expect(within(dossier).getByRole('button', { name: 'Подтверждено' })).toHaveAttribute(
        'aria-pressed',
        'true',
      ),
    );
    expect(within(dossier).getByText('История проверок (1)')).toBeInTheDocument();
    expect(within(dossier).getByText(/Ссылка видна в HTML/)).toBeInTheDocument();
  });

  it('shows demo workspaces as read-only in the dossier', async () => {
    const user = userEvent.setup();
    createFakeApi();
    renderAt('/w/demo-atlas-workspace');

    expect(
      await screen.findByRole('heading', { name: 'Демо: публичный веб', level: 1 }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Слои' }));
    await user.click(
      await screen.findByRole('button', { name: /Публичный реестр климатических данных/ }),
    );
    const dossier = screen.getByRole('complementary', { name: 'Досье объекта' });
    expect(await within(dossier).findByRole('heading', { name: 'Публичный реестр климатических данных' })).toBeInTheDocument();
    expect(within(dossier).getAllByText('демо').length).toBeGreaterThan(0);
    // No note form / manual edge form in the read-only demo workspace.
    expect(within(dossier).queryByLabelText('Заметка к объекту')).not.toBeInTheDocument();
    expect(within(dossier).queryByRole('button', { name: /Добавить связь/ })).not.toBeInTheDocument();
  });

  it('jumps to a search suggestion and applies Enter as a sheet filter', async () => {
    const user = userEvent.setup();
    const { state } = createFakeApi();
    renderAt('/');

    await screen.findByRole('heading', { name: 'Глобальный атлас', level: 1 });
    const searchInput = screen.getByRole('combobox', { name: 'Поиск по атласу' });

    await user.type(searchInput, 'климат');
    const option = await screen.findByRole('option', { name: /Публичный реестр климатических данных/ });
    await user.click(option);
    expect(searchInput).toHaveValue('');
    const dossier = screen.getByRole('complementary', { name: 'Досье объекта' });
    expect(
      await within(dossier).findByRole('heading', { name: 'Публичный реестр климатических данных' }),
    ).toBeInTheDocument();

    // Enter without a highlighted suggestion applies the query as a filter.
    await user.type(searchInput, 'методика{Enter}');
    expect(await screen.findByText(/Фильтр листа: «методика»/)).toBeInTheDocument();
    await waitFor(() => {
      const graphCall = [...state.calls]
        .reverse()
        .find((call) => call.url.startsWith('/api/graph') && call.url.includes('q='));
      expect(graphCall?.url).toContain('q=%D0%BC%D0%B5%D1%82%D0%BE%D0%B4%D0%B8%D0%BA%D0%B0');
    });

    // Clearing the chip removes the filter.
    await user.click(screen.getByRole('button', { name: 'Снять текстовый фильтр' }));
    await waitFor(() => expect(screen.queryByText(/Фильтр листа:/)).not.toBeInTheDocument());
  });

  it('starts a crawl from the research tab, shows the live monitor and pauses it', async () => {
    const user = userEvent.setup();
    createFakeApi();
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    const journal = screen.getByRole('complementary', { name: 'Журнал исследования' });
    const urlField = within(journal).getByLabelText('Стартовый URL');
    await user.type(urlField, 'https://data.example/climate');
    await user.click(within(journal).getByRole('button', { name: 'Запустить обход' }));

    expect(await within(journal).findByText('Идёт обход')).toBeInTheDocument();
    expect(within(journal).getByText('Обход запущен.')).toBeInTheDocument();
    expect(within(journal).getByText(/Загружено/)).toHaveTextContent('Загружено 2');

    // While a job is active the form is locked.
    expect(within(journal).getByRole('button', { name: 'Обход уже идёт' })).toBeDisabled();
    expect(urlField).toBeDisabled();

    await user.click(within(journal).getByRole('button', { name: /Пауза/ }));
    expect(await within(journal).findByText('Пауза', { selector: '.job__status' })).toBeInTheDocument();
    expect(await within(journal).findByRole('button', { name: /Продолжить/ })).toBeInTheDocument();
  });

  it('validates the crawl form before hitting the API', async () => {
    const user = userEvent.setup();
    const { state } = createFakeApi();
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    const journal = screen.getByRole('complementary', { name: 'Журнал исследования' });
    await user.click(within(journal).getByRole('button', { name: 'Запустить обход' }));
    expect(await within(journal).findByRole('alert')).toHaveTextContent('Укажите стартовый URL');

    await user.type(within(journal).getByLabelText('Стартовый URL'), 'ftp://data.example');
    await user.click(within(journal).getByRole('button', { name: 'Запустить обход' }));
    expect(await within(journal).findByRole('alert')).toHaveTextContent('http:// или https://');

    expect(state.calls.some((call) => call.method === 'POST' && call.url.endsWith('/crawl'))).toBe(false);
  });

  it('collapses panels into drawers on a phone viewport and keeps only one open', async () => {
    const user = userEvent.setup();
    setViewport(390);
    createFakeApi();
    renderAt('/w/ws-1');

    expect(await screen.findByRole('heading', { name: 'Климатические данные', level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole('complementary', { name: 'Журнал исследования' })).not.toBeInTheDocument();
    expect(screen.queryByRole('complementary', { name: 'Досье объекта' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Показать журнал исследования' }));
    const journal = screen.getByRole('complementary', { name: 'Журнал исследования' });
    expect(journal).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Закрыть панель' })).toBeInTheDocument();

    await user.click(within(journal).getByRole('tab', { name: 'Слои' }));
    await user.click(await within(journal).findByRole('button', { name: /Публичный реестр климатических данных/ }));

    const dossier = await screen.findByRole('complementary', { name: 'Досье объекта' });
    expect(await within(dossier).findByRole('heading', { name: 'Публичный реестр климатических данных' })).toBeInTheDocument();
    expect(screen.queryByRole('complementary', { name: 'Журнал исследования' })).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() =>
      expect(screen.queryByRole('complementary', { name: 'Досье объекта' })).not.toBeInTheDocument(),
    );
    expect(screen.queryByRole('button', { name: 'Закрыть панель' })).not.toBeInTheDocument();
  });

  it('does not leak stale dossier content when switching research workspaces or going global', async () => {
    const user = userEvent.setup();
    const secondWorkspace = makeWorkspace({
      id: 'ws-2',
      title: 'Второе исследование',
      seed_url: 'https://second.example/',
    });
    const api = createFakeApi({
      extraWorkspaces: [secondWorkspace],
      workspaceContent: {
        'ws-1': { titleSuffix: ' — A', excerpt: 'CONTENT_A только первое исследование' },
        'ws-2': { titleSuffix: ' — B', excerpt: 'CONTENT_B только второе исследование' },
      },
      nodeDetailDelayMs: { 'ws-2': 80 },
    });
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    await user.click(screen.getByRole('tab', { name: 'Слои' }));
    await user.click(await screen.findByRole('button', { name: /Публичный реестр климатических данных/ }));

    const dossier = screen.getByRole('complementary', { name: 'Досье объекта' });
    expect(
      await within(dossier).findByRole('heading', {
        name: 'Публичный реестр климатических данных — A',
      }),
    ).toBeInTheDocument();
    expect(within(dossier).getAllByText(/CONTENT_A/).length).toBeGreaterThan(0);

    // Edge dossier in A requests its own workspace context.
    await user.click(within(dossier).getByRole('button', { name: /Методика измерений/ }));
    expect(await within(dossier).findByRole('heading', { name: 'Гиперссылка' })).toBeInTheDocument();
    expect(within(dossier).getByText('Климатические данные')).toBeInTheDocument();
    await waitFor(() =>
      expect(
        api.state.calls.some(
          (call) =>
            call.method === 'GET' && call.url === '/api/edges/e-link?workspace_id=ws-1',
        ),
      ).toBe(true),
    );

    await user.click(screen.getByRole('tab', { name: 'Исследования' }));
    const secondWorkspaceButton = (await screen.findByText('Второе исследование')).closest('button');
    expect(secondWorkspaceButton).not.toBeNull();
    await user.click(secondWorkspaceButton!);

    await waitFor(() => expect(screen.queryByText(/CONTENT_A/)).not.toBeInTheDocument());
    expect(screen.queryByRole('heading', { name: /— A/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Гиперссылка' })).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Второе исследование', level: 1 })).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Слои' }));
    await user.click(
      await within(screen.getByRole('complementary', { name: 'Журнал исследования' })).findByRole(
        'button',
        { name: /Публичный реестр климатических данных/ },
      ),
    );

    const dossierB = screen.getByRole('complementary', { name: 'Досье объекта' });
    expect(within(dossierB).queryByText(/CONTENT_A/)).not.toBeInTheDocument();
    expect(within(dossierB).getByLabelText('Загружаем досье')).toBeInTheDocument();
    expect(
      await within(dossierB).findByRole('heading', {
        name: 'Публичный реестр климатических данных — B',
      }),
    ).toBeInTheDocument();
    expect(within(dossierB).getAllByText(/CONTENT_B/).length).toBeGreaterThan(0);
    expect(within(dossierB).queryByText(/CONTENT_A/)).not.toBeInTheDocument();

    // Opening the same edge in workspace B uses B's workspace context and
    // never renders the stale dossier/history from workspace A.
    await user.click(within(dossierB).getByRole('button', { name: /Методика измерений/ }));
    expect(
      await within(dossierB).findByRole('heading', { name: 'Гиперссылка' }),
    ).toBeInTheDocument();
    expect(within(dossierB).getByText('Второе исследование')).toBeInTheDocument();
    expect(within(dossierB).queryByText('Климатические данные')).not.toBeInTheDocument();
    expect(within(dossierB).queryByText(/CONTENT_A/)).not.toBeInTheDocument();
    await waitFor(() =>
      expect(
        api.state.calls.some(
          (call) =>
            call.method === 'GET' && call.url === '/api/edges/e-link?workspace_id=ws-2',
        ),
      ).toBe(true),
    );

    await user.click(screen.getByRole('button', { name: 'Глобальный' }));
    await waitFor(() => expect(screen.queryByText(/CONTENT_B/)).not.toBeInTheDocument());
    expect(await screen.findByRole('heading', { name: 'Глобальный атлас', level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /— B/ })).not.toBeInTheDocument();
  });

  it('opens the system dialog with honest capability limits', async () => {
    const user = userEvent.setup();
    createFakeApi();
    renderAt('/');

    await screen.findByRole('heading', { name: 'Глобальный атлас', level: 1 });
    await user.click(screen.getByRole('button', { name: /О системе/ }));
    const dialog = await screen.findByRole('dialog', { name: 'О системе и границах данных' });
    expect(within(dialog).getByText(/не зеркало интернета/)).toBeInTheDocument();
    expect(within(dialog).getByText(/AI-анализ/)).toBeInTheDocument();
    expect(within(dialog).getAllByText(/выключен/).length).toBeGreaterThan(0);
    expect(within(dialog).getByText(/localhost/)).toBeInTheDocument();

    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'О системе и границах данных' })).not.toBeInTheDocument(),
    );
  });

  it('switches map views, aggregates domains, highlights search and opens a cluster dossier', async () => {
    const user = userEvent.setup();
    createFakeApi();
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    expect(await screen.findByText(/4 объекта · 4 связи/)).toBeInTheDocument();

    const modes = screen.getByRole('group', { name: 'Вид карты' });
    await user.click(within(modes).getByRole('button', { name: 'Домены' }));
    expect(await screen.findByText(/2 объекта · 2 связи/)).toBeInTheDocument();
    expect(screen.getByText('агрегация по доменам')).toBeInTheDocument();

    const journal = screen.getByRole('complementary', { name: 'Журнал исследования' });
    await user.click(within(journal).getByRole('tab', { name: 'Слои' }));
    const clusterButton = await within(journal).findByRole('button', { name: /data\.example/ });
    await user.click(clusterButton);
    const dossier = screen.getByRole('complementary', { name: 'Досье объекта' });
    expect(await within(dossier).findByRole('heading', { name: 'Группа домена' })).toBeInTheDocument();
    expect(within(dossier).getByText('Участники группы')).toBeInTheDocument();
    expect(within(dossier).getByText(/Публичный реестр климатических данных/)).toBeInTheDocument();

    await user.click(within(dossier).getByRole('button', { name: 'Развернуть домен на карте' }));
    expect(await screen.findByText(/4 объекта · 4 связи/)).toBeInTheDocument();
    expect(screen.queryByText('агрегация по доменам')).not.toBeInTheDocument();

    const highlight = screen.getByLabelText('Подсветить объекты на карте');
    await user.type(highlight, 'климат');
    expect(await screen.findByText('Подсвечено объектов: 1')).toBeInTheDocument();
    await user.clear(highlight);
    await user.type(highlight, 'нет-такого');
    expect(await screen.findByText(/Совпадений на листе нет/)).toBeInTheDocument();
  });

  it('shows snapshot history with 304 and failure observations for a local page', async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    await user.click(screen.getByRole('tab', { name: 'Слои' }));
    await user.click(
      await screen.findByRole('button', { name: /Публичный реестр климатических данных/ }),
    );
    const dossier = screen.getByRole('complementary', { name: 'Досье объекта' });
    expect(await within(dossier).findByRole('heading', { name: 'История снимков' })).toBeInTheDocument();
    expect(await within(dossier).findByText('304 · не изменялась')).toBeInTheDocument();
    expect(within(dossier).getByText('временная ошибка')).toBeInTheDocument();
    expect(within(dossier).getByText(/только неудачная проверка/)).toBeInTheDocument();

    await user.click(
      await within(dossier).findByRole('button', { name: /304 · не изменялась/ }),
    );
    expect(
      await within(dossier).findByText(/Текст из прошлого успешного снимка/),
    ).toBeInTheDocument();
    expect(within(dossier).getByText(/Ссылки снимка \(1\)/)).toBeInTheDocument();
    expect(
      api.state.calls.some(
        (call) => call.method === 'GET' && call.url === '/api/snapshots/snap-304?workspace_id=ws-1',
      ),
    ).toBe(true);
  });

  it('validates, saves and runs a crawl schedule', async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    expect(await screen.findByRole('heading', { name: 'Расписание обхода' })).toBeInTheDocument();
    const urlInput = screen.getByLabelText('Стартовый URL расписания');
    await waitFor(() => expect(urlInput).toHaveValue('https://data.example/climate'));

    const interval = screen.getByLabelText('Интервал, мин');
    await user.clear(interval);
    await user.type(interval, '5');
    await user.click(screen.getByRole('button', { name: 'Создать расписание' }));
    expect(await screen.findByText(/Интервал — целое число минут от 15/)).toBeInTheDocument();
    expect(api.state.calls.some((call) => call.method === 'PUT' && call.url.endsWith('/schedule'))).toBe(false);

    await user.clear(interval);
    await user.type(interval, '60');
    await user.click(screen.getByRole('button', { name: 'Создать расписание' }));
    expect(await screen.findByText('Следующий запуск')).toBeInTheDocument();
    expect(screen.getByText('включено')).toBeInTheDocument();
    const putCall = api.state.calls.find((call) => call.method === 'PUT' && call.url.endsWith('/schedule'));
    expect(putCall?.body).toMatchObject({
      enabled: true,
      root_url: 'https://data.example/climate',
      interval_minutes: 60,
      timezone: expect.any(String),
    });

    await user.click(screen.getByRole('button', { name: 'Запустить сейчас' }));
    await waitFor(() =>
      expect(
        api.state.calls.some(
          (call) => call.method === 'POST' && call.url.endsWith('/schedule/run-now'),
        ),
      ).toBe(true),
    );
    expect(api.state.jobs.some((job) => job.id === 'job-sched')).toBe(true);
    expect(await screen.findByText(/Повтор обхода|Идёт обход/)).toBeInTheDocument();
  });

  it('reruns a previous crawl with edited parameters and extra URLs', async () => {
    const user = userEvent.setup();
    const oldJob = makeJob({
      id: 'job-old',
      root_url: 'https://data.example/climate',
      pages_not_modified: 2,
      pages_changed: 1,
      pages_removed: 0,
      created_at: '2026-12-19T10:00:00Z',
      finished_at: '2026-12-19T10:05:00Z',
    });
    const api = createFakeApi({ jobs: [oldJob] });
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    const summary = await screen.findByText(/Прошлые обходы/);
    await user.click(summary);
    const history = summary.closest('details')!;
    await user.click(within(history).getByRole('button', { name: 'Журнал' }));
    await waitFor(() => expect(history.textContent).toContain('не изменялось 2'));
    expect(history.textContent).toContain('изменилось 1');
    await user.click(within(history).getByRole('button', { name: 'Параметры' }));

    const form = await screen.findByRole('form', { name: 'Повторный обход с параметрами' });
    await user.type(
      within(form).getByLabelText(/Дополнительные URL/),
      'https://data.example/methods',
    );
    const pages = within(form).getByLabelText('Страниц всего');
    await user.clear(pages);
    await user.type(pages, '10');
    await user.click(within(form).getByRole('button', { name: 'Запустить повтор' }));

    await waitFor(() =>
      expect(
        api.state.calls.some(
          (call) => call.method === 'POST' && call.url.endsWith('/crawl/jobs/job-old/rerun'),
        ),
      ).toBe(true),
    );
    const rerunCall = api.state.calls.find(
      (call) => call.method === 'POST' && call.url.endsWith('/crawl/jobs/job-old/rerun'),
    );
    expect(rerunCall?.body).toMatchObject({
      url: 'https://data.example/climate',
      urls: ['https://data.example/climate', 'https://data.example/methods'],
      max_pages: 10,
      max_depth: 1,
      follow_external: true,
    });
    expect(await screen.findByText(/Повтор обхода/)).toBeInTheDocument();
  });

  it('filters the evidence review queue and sends atomic batch reviews with comments', async () => {
    const user = userEvent.setup();
    const api = createFakeApi({ reviewItems: reviewFixtures() });
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    await user.click(screen.getByRole('tab', { name: 'Проверка' }));
    expect(await screen.findByText('Связи в очереди')).toBeInTheDocument();
    expect(await screen.findByText(/источник изменился после обнаружения связи/)).toBeInTheDocument();
    expect(screen.getByText(/без полной цитаты: 1/)).toBeInTheDocument();

    await user.click(screen.getByRole('checkbox', { name: /Только устаревшие наблюдения/ }));
    await user.click(screen.getByRole('button', { name: 'Применить фильтры' }));
    await waitFor(() =>
      expect(api.state.calls.some((call) => call.url.includes('stale_only=true'))).toBe(true),
    );
    await user.click(screen.getByRole('checkbox', { name: /Только устаревшие наблюдения/ }));
    await user.click(screen.getByRole('button', { name: 'Применить фильтры' }));

    const itemBoxes = await screen.findAllByRole('checkbox', { name: /Выбрать связь/ });
    expect(itemBoxes).toHaveLength(2);
    await user.click(itemBoxes[0]);
    await user.type(screen.getByLabelText(/Комментарий к проверке/), 'Проверил первоисточник');
    await user.click(screen.getByRole('button', { name: 'Подтвердить выбранные' }));

    await waitFor(() => expect(api.state.reviewBatches).toHaveLength(1));
    expect(api.state.reviewBatches[0].body).toMatchObject({
      edge_ids: ['e-mention'],
      action: 'confirm',
      comment: 'Проверил первоисточник',
    });

    const refreshedBoxes = await screen.findAllByRole('checkbox', { name: /Выбрать связь/ });
    await user.click(refreshedBoxes[0]);
    await user.type(screen.getByLabelText(/Комментарий к проверке/), 'Уточнение без смены статуса');
    await user.click(screen.getByRole('button', { name: 'Комментарий' }));
    await waitFor(() => expect(api.state.reviewBatches).toHaveLength(2));
    expect(api.state.reviewBatches[1].body).toMatchObject({
      edge_ids: ['e-mention'],
      action: 'comment',
      comment: 'Уточнение без смены статуса',
    });
    expect((api.state.reviewBatches[1].body as { status?: string }).status).toBeUndefined();

    // Batch rejection is reflected in the same scoped edge history/dossier.
    const rejectBoxes = await screen.findAllByRole('checkbox', { name: /Выбрать связь/ });
    await user.click(rejectBoxes[0]);
    await user.type(screen.getByLabelText(/Комментарий к проверке/), 'Отклонено пакетом');
    await user.click(screen.getByRole('button', { name: 'Отклонить выбранные' }));
    await waitFor(() => expect(api.state.reviewBatches).toHaveLength(3));
    expect(api.state.reviewBatches[2].body).toMatchObject({
      edge_ids: ['e-mention'],
      action: 'reject',
      comment: 'Отклонено пакетом',
    });

    await user.click(screen.getByRole('tab', { name: 'Слои' }));
    const journal = screen.getByRole('complementary', { name: 'Журнал исследования' });
    await user.click(
      await within(journal).findByRole('button', { name: /Публичный реестр климатических данных/ }),
    );
    const dossier = screen.getByRole('complementary', { name: 'Досье объекта' });
    await within(dossier).findByRole('heading', { name: 'Публичный реестр климатических данных' });
    await user.click(within(dossier).getByRole('button', { name: /Открытые данные/ }));
    expect(await within(dossier).findByRole('heading', { name: 'Упоминание' })).toBeInTheDocument();
    expect(within(dossier).getByText('История проверок (3)')).toBeInTheDocument();
    expect(within(dossier).getByText(/Проверил первоисточник/)).toBeInTheDocument();
    expect(within(dossier).getByText(/Уточнение без смены статуса/)).toBeInTheDocument();
    expect(within(dossier).getByText(/Отклонено пакетом/)).toBeInTheDocument();
    expect(within(dossier).getByRole('button', { name: 'Отклонено' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(
      api.state.calls.some(
        (call) =>
          call.method === 'GET' && call.url === '/api/edges/e-mention?workspace_id=ws-1',
      ),
    ).toBe(true);
  });

  it('keeps review batch actions read-only for the demo workspace', async () => {
    const user = userEvent.setup();
    createFakeApi({ reviewItems: reviewFixtures() });
    renderAt('/w/demo-atlas-workspace');

    await screen.findByRole('heading', { name: 'Демо: публичный веб', level: 1 });
    await user.click(screen.getByRole('tab', { name: 'Проверка' }));
    expect(
      await screen.findByText(/Демо-набор доступен только для чтения: просмотр очереди открыт/),
    ).toBeInTheDocument();
    const box = (await screen.findAllByRole('checkbox', { name: /Выбрать связь/ }))[0];
    await user.click(box);
    expect(screen.getByRole('button', { name: 'Подтвердить выбранные' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Отклонить выбранные' })).toBeDisabled();
    expect(screen.getAllByRole('button', { name: 'Комментарий' })[0]).toBeDisabled();
  });

  it('compares two completed crawls, groups differences and toggles the map overlay', async () => {
    const user = userEvent.setup();
    const jobs = [
      makeJob({
        id: 'job-head',
        status: 'completed',
        created_at: '2026-12-22T09:50:00Z',
        started_at: '2026-12-22T09:51:00Z',
        finished_at: '2026-12-22T10:00:00Z',
        pages_failed: 1,
        pages_skipped: 1,
      }),
      makeJob({
        id: 'job-base',
        status: 'completed',
        created_at: '2026-12-20T09:50:00Z',
        started_at: '2026-12-20T09:51:00Z',
        finished_at: '2026-12-20T10:00:00Z',
      }),
    ];
    const comparison = compareFixture('job-base', 'job-head');
    const api = createFakeApi({ jobs, comparison });
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    await user.click(screen.getByRole('tab', { name: 'Сравнение' }));
    expect(await screen.findByRole('heading', { name: 'Сравнение обходов' })).toBeInTheDocument();
    const baseSelect = screen.getByLabelText('Базовый обход (было)');
    const headSelect = screen.getByLabelText('Проверяемый обход (стало)');
    await waitFor(() => {
      expect(baseSelect).toHaveValue('job-base');
      expect(headSelect).toHaveValue('job-head');
    });

    await user.click(screen.getByRole('button', { name: 'Сравнить и показать на карте' }));
    await waitFor(() => expect(api.state.compareRequests).toHaveLength(1));
    expect(api.state.compareRequests[0]).toContain('base_job_id=job-base');
    expect(api.state.compareRequests[0]).toContain('head_job_id=job-head');

    expect(await screen.findByText('Сводка различий')).toBeInTheDocument();
    expect(screen.getByText('Удалённые страницы (только 404/410)')).toBeInTheDocument();
    expect(screen.getByText('Не проверено (не считается удалением)')).toBeInTheDocument();
    expect(screen.getByText('Новая страница')).toBeInTheDocument();
    expect(screen.getAllByText(/частичный обход/).length).toBeGreaterThan(0);
    expect(await screen.findByText(/Наложение сравнения:/)).toBeInTheDocument();

    const clearButtons = await screen.findAllByRole('button', { name: /Снять наложение/ });
    await user.click(clearButtons[0]);
    await waitFor(() => expect(screen.queryByText(/Наложение сравнения:/)).not.toBeInTheDocument());
    expect(await screen.findByRole('heading', { name: 'Климатические данные', level: 1 })).toBeInTheDocument();
  });

  it('shows health components and metrics in the system dialog, traps Tab and restores focus', async () => {
    const user = userEvent.setup();
    createFakeApi();
    renderAt('/');

    await screen.findByRole('heading', { name: 'Глобальный атлас', level: 1 });
    const trigger = screen.getByRole('button', { name: /О системе/ });
    await user.click(trigger);
    const dialog = await screen.findByRole('dialog', { name: 'О системе и границах данных' });
    expect(await within(dialog).findByText('Состояние и наблюдаемость')).toBeInTheDocument();
    expect(within(dialog).getAllByText('в норме').length).toBeGreaterThan(0);
    expect(within(dialog).getByText(/Средняя длительность обхода/)).toBeInTheDocument();
    expect(within(dialog).getByText('123.4 мс')).toBeInTheDocument();

    const closeButton = within(dialog).getByRole('button', { name: 'Закрыть справку' });
    const refreshButton = within(dialog).getByRole('button', { name: /Обновить состояние/ });
    refreshButton.focus();
    await user.tab();
    expect(document.activeElement).toBe(closeButton);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(refreshButton);

    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'О системе и границах данных' })).not.toBeInTheDocument(),
    );
    expect(document.activeElement).toBe(trigger);
  });

  it('traps focus inside a phone drawer and returns it to the trigger after Escape', async () => {
    const user = userEvent.setup();
    setViewport(390);
    createFakeApi();
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    const trigger = screen.getByRole('button', { name: 'Показать журнал исследования' });
    await user.click(trigger);
    const journal = screen.getByRole('complementary', { name: 'Журнал исследования' });
    const closeButton = within(journal).getByRole('button', { name: 'Свернуть журнал' });
    await waitFor(() => expect(document.activeElement).toBe(closeButton));

    const focusable = Array.from(
      journal.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    expect(first).toBe(closeButton);
    last.focus();
    await user.tab();
    expect(document.activeElement).toBe(first);

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() =>
      expect(screen.queryByRole('complementary', { name: 'Журнал исследования' })).not.toBeInTheDocument(),
    );
    expect(document.activeElement).toBe(trigger);
  });

  it('has no axe-detectable structural accessibility violations on the main screen (color contrast is checked in the browser audit)', async () => {
    const user = userEvent.setup();
    createFakeApi({ jobs: [makeJob({ id: 'job-old' })] });
    renderAt('/w/ws-1');

    await screen.findByRole('heading', { name: 'Климатические данные', level: 1 });
    await user.click(screen.getByRole('tab', { name: 'Проверка' }));
    await screen.findByText('Связи в очереди');
    await user.click(screen.getByRole('tab', { name: 'Исследования' }));

    const results = await axe.run(document.body, {
      rules: { 'color-contrast': { enabled: false } },
    });
    const summary = results.violations.map(
      (violation) =>
        `${violation.id} (${violation.impact}): ${violation.nodes
          .map((node) => node.target.join(' '))
          .slice(0, 4)
          .join(' | ')}`,
    );
    expect(summary).toEqual([]);
  });
});
