import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import App from './App';
import { AtlasProvider } from './state/AtlasContext';
import type {
  EdgeDetail,
  GraphEdge,
  GraphNode,
  GraphResponse,
  NodeDetail,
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
}

function createFakeApi(options?: {
  extraWorkspaces?: Workspace[];
  workspaceContent?: Record<string, FakeWorkspaceContent>;
  nodeDetailDelayMs?: Record<string, number>;
}) {
  const state: FakeState = {
    workspaces: [ownWorkspace, demoWorkspace, ...(options?.extraWorkspaces ?? [])],
    edges: baseEdges('ws-1', false),
    calls: [],
    jobStatus: 'running',
    workspaceContent: options?.workspaceContent ?? {},
    nodeDetailDelayMs: options?.nodeDetailDelayMs ?? {},
  };

  const json = (body: unknown, status = 200) =>
    ({
      ok: status >= 200 && status < 300,
      status,
      text: async () => (body === undefined ? '' : JSON.stringify(body)),
    }) as unknown as Response;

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
    let edges = baseEdges(edgeWorkspaceId, isDemo).filter((edge) =>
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
    const edges = state.edges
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

  function edgeDetail(id: string): EdgeDetail | null {
    const edge = state.edges.find((item) => item.id === id);
    if (!edge) return null;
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
    };
  }

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const method = (init?.method ?? 'GET').toUpperCase();
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    state.calls.push({ method, url: url.pathname + url.search, body });
    const path = url.pathname;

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
    if (method === 'GET' && path === '/api/workspaces/ws-1/jobs') return json([]);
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
    const edgeMatch = /^\/api\/edges\/([^/]+)$/.exec(path);
    if (edgeMatch && method === 'GET') {
      const detail = edgeDetail(decodeURIComponent(edgeMatch[1]));
      return detail ? json(detail) : json({ detail: 'Связь не найдена' }, 404);
    }
    if (edgeMatch && method === 'PATCH') {
      const edge = state.edges.find((item) => item.id === decodeURIComponent(edgeMatch[1]));
      if (!edge) return json({ detail: 'Связь не найдена' }, 404);
      if (edge.workspace_id === 'demo-atlas-workspace') {
        return json({ detail: 'Демо-исследование доступно только для просмотра.' }, 409);
      }
      const update = body as { verification_status: VerificationStatus; note?: string };
      const previous = edge.verification_status;
      edge.verification_status = update.verification_status;
      edge.meta = {
        ...edge.meta,
        verification_history: [
          { from: previous, to: update.verification_status, at: ISO, note: update.note ?? null },
        ],
      };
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
    createFakeApi();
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
        ([url, init]) => String(url) === '/api/edges/e-link' && init?.method === 'PATCH',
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
    expect(within(dossier).getByText('История проверок')).toBeInTheDocument();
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
    createFakeApi({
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

    await user.click(screen.getByRole('tab', { name: 'Исследования' }));
    const secondWorkspaceButton = (await screen.findByText('Второе исследование')).closest('button');
    expect(secondWorkspaceButton).not.toBeNull();
    await user.click(secondWorkspaceButton!);

    await waitFor(() => expect(screen.queryByText(/CONTENT_A/)).not.toBeInTheDocument());
    expect(screen.queryByRole('heading', { name: /— A/ })).not.toBeInTheDocument();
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
});
