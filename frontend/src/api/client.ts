import type {
  AIAnalyzeResult,
  AIRelationsResult,
  AuthSessionInfo,
  AuthSessionResponse,
  Collection,
  CompareResponse,
  CrawlCreate,
  CrawlJob,
  CrawlRerunInput,
  CrawlSchedule,
  CrawlScheduleInput,
  EdgeDetail,
  EdgeReviewEvent,
  GraphEdge,
  GraphResponse,
  ManualEdgeCreate,
  ManualNodeCreate,
  NodeDetail,
  NodeHistoryResponse,
  Note,
  PageSnapshot,
  ReviewBatchResponse,
  ReviewQueueQuery,
  ReviewQueueResponse,
  SearchResponse,
  SystemInfo,
  WebSearchResponse,
  Workspace,
  WorkspaceMember,
  WorkspaceRole,
} from './types';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

let csrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

const AUTH_NO_HANDLER_PATHS = new Set([
  '/api/auth/login',
  '/api/auth/register',
  '/api/auth/me',
]);
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

type QueryValue = string | number | boolean | null | undefined;

function withQuery(path: string, params?: Record<string, QueryValue>): string {
  if (!params) return path;
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    search.set(key, String(value));
  }
  const qs = search.toString();
  return qs ? `${path}?${qs}` : path;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? 'GET').toUpperCase();
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
    ...((init?.headers as Record<string, string> | undefined) ?? {}),
  };
  if (!SAFE_METHODS.has(method) && csrfToken) {
    headers['X-CSRF-Token'] = csrfToken;
  }
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      credentials: 'include',
      headers,
    });
  } catch {
    throw new ApiError(0, 'Сервер API недоступен. Проверьте, что backend запущен (порт 8000).');
  }
  if (response.status === 401) {
    const barePath = path.split('?')[0];
    if (!AUTH_NO_HANDLER_PATHS.has(barePath)) {
      csrfToken = null;
      unauthorizedHandler?.();
    }
  }
  if (response.status === 204) return undefined as T;
  const raw = await response.text();
  let data: unknown = null;
  if (raw) {
    try {
      data = JSON.parse(raw);
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    let detail = `Ошибка запроса (HTTP ${response.status})`;
    if (data && typeof data === 'object' && 'detail' in data) {
      const rawDetail = (data as { detail: unknown }).detail;
      if (typeof rawDetail === 'string') detail = rawDetail;
      else if (Array.isArray(rawDetail)) {
        detail = rawDetail
          .map((item) => (item && typeof item === 'object' && 'msg' in item ? String(item.msg) : String(item)))
          .join('; ');
      }
    }
    throw new ApiError(response.status, detail);
  }
  return data as T;
}

function jsonBody(payload: unknown): RequestInit {
  return { method: 'POST', body: JSON.stringify(payload) };
}

export interface GraphQuery {
  mode: 'global' | 'local';
  workspaceId?: string | null;
  nodeTypes?: string[];
  edgeTypes?: string[];
  q?: string;
  group?: boolean;
  includeRejected?: boolean;
  limit?: number;
}

export const api = {
  authMe: () => request<AuthSessionResponse>('/api/auth/me'),
  register: (body: { email: string; display_name: string; password: string }) =>
    request<AuthSessionResponse>('/api/auth/register', jsonBody(body)),
  login: (body: { email: string; password: string }) =>
    request<AuthSessionResponse>('/api/auth/login', jsonBody(body)),
  logout: () => request<void>('/api/auth/logout', { method: 'POST' }),
  logoutAll: () => request<void>('/api/auth/logout-all', { method: 'POST' }),
  changePassword: (body: { current_password: string; new_password: string }) =>
    request<AuthSessionResponse>('/api/auth/change-password', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  authSessions: () => request<AuthSessionInfo[]>('/api/auth/sessions'),
  revokeSession: (sessionId: string) =>
    request<void>(`/api/auth/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' }),

  system: () => request<SystemInfo>('/api/system'),
  workspaces: () => request<Workspace[]>('/api/workspaces'),
  createWorkspace: (body: { title: string; query?: string; description?: string }) =>
    request<Workspace>('/api/workspaces', jsonBody(body)),
  members: (workspaceId: string) =>
    request<WorkspaceMember[]>(`/api/workspaces/${encodeURIComponent(workspaceId)}/members`),
  addMember: (workspaceId: string, body: { email: string; role: WorkspaceRole }) =>
    request<WorkspaceMember>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/members`,
      jsonBody(body),
    ),
  updateMember: (workspaceId: string, userId: string, role: WorkspaceRole) =>
    request<WorkspaceMember>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`,
      { method: 'PATCH', body: JSON.stringify({ role }) },
    ),
  removeMember: (workspaceId: string, userId: string) =>
    request<void>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`,
      { method: 'DELETE' },
    ),
  updateWorkspace: (id: string, body: { title?: string; query?: string | null; description?: string | null }) =>
    request<Workspace>(`/api/workspaces/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
  deleteWorkspace: (id: string) =>
    request<void>(`/api/workspaces/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  seedDemo: () => request<{ created: boolean; workspace: Workspace }>('/api/demo/seed', { method: 'POST' }),

  graph: (query: GraphQuery) =>
    request<GraphResponse>(
      withQuery('/api/graph', {
        mode: query.mode,
        workspace_id: query.mode === 'local' ? query.workspaceId : undefined,
        node_types: query.nodeTypes?.length ? query.nodeTypes.join(',') : undefined,
        edge_types: query.edgeTypes?.length ? query.edgeTypes.join(',') : undefined,
        q: query.q?.trim() || undefined,
        group: query.group ? true : undefined,
        include_rejected: query.includeRejected ? true : undefined,
        limit: query.limit,
      }),
    ),
  nodeDetail: (nodeId: string, workspaceId?: string | null) =>
    request<NodeDetail>(
      withQuery(`/api/nodes/${encodeURIComponent(nodeId)}`, { workspace_id: workspaceId || undefined }),
    ),
  edgeDetail: (edgeId: string, workspaceId: string) =>
    request<EdgeDetail>(
      withQuery(`/api/edges/${encodeURIComponent(edgeId)}`, { workspace_id: workspaceId }),
    ),
  updateEdge: (
    edgeId: string,
    workspaceId: string,
    body: { verification_status: string; note?: string | null },
  ) =>
    request<GraphEdge>(
      withQuery(`/api/edges/${encodeURIComponent(edgeId)}`, { workspace_id: workspaceId }),
      {
        method: 'PATCH',
        body: JSON.stringify(body),
      },
    ),

  search: (params: { q: string; mode: 'global' | 'local'; workspaceId?: string | null }) =>
    request<SearchResponse>(
      withQuery('/api/search', {
        q: params.q,
        mode: params.mode,
        workspace_id: params.mode === 'local' ? params.workspaceId : undefined,
      }),
    ),
  searchWeb: (q: string) => request<WebSearchResponse>(withQuery('/api/search/web', { q, limit: 8 })),

  startCrawl: (workspaceId: string, body: CrawlCreate) =>
    request<CrawlJob>(`/api/workspaces/${encodeURIComponent(workspaceId)}/crawl`, jsonBody(body)),
  listJobs: (workspaceId: string) =>
    request<CrawlJob[]>(`/api/workspaces/${encodeURIComponent(workspaceId)}/jobs`),
  job: (jobId: string) => request<CrawlJob>(`/api/crawl/jobs/${encodeURIComponent(jobId)}`),
  pauseJob: (jobId: string) => request<CrawlJob>(`/api/crawl/jobs/${encodeURIComponent(jobId)}/pause`, { method: 'POST' }),
  resumeJob: (jobId: string) => request<CrawlJob>(`/api/crawl/jobs/${encodeURIComponent(jobId)}/resume`, { method: 'POST' }),
  cancelJob: (jobId: string) => request<CrawlJob>(`/api/crawl/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' }),
  rerunJob: (jobId: string, body?: CrawlRerunInput) =>
    request<CrawlJob>(`/api/crawl/jobs/${encodeURIComponent(jobId)}/rerun`, {
      method: 'POST',
      body: JSON.stringify(body ?? {}),
    }),

  schedule: (workspaceId: string) =>
    request<CrawlSchedule | null>(`/api/workspaces/${encodeURIComponent(workspaceId)}/schedule`),
  saveSchedule: (workspaceId: string, body: CrawlScheduleInput) =>
    request<CrawlSchedule>(`/api/workspaces/${encodeURIComponent(workspaceId)}/schedule`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  deleteSchedule: (workspaceId: string) =>
    request<void>(`/api/workspaces/${encodeURIComponent(workspaceId)}/schedule`, { method: 'DELETE' }),
  runScheduleNow: (workspaceId: string) =>
    request<CrawlJob>(`/api/workspaces/${encodeURIComponent(workspaceId)}/schedule/run-now`, {
      method: 'POST',
    }),

  nodeHistory: (nodeId: string, workspaceId: string, limit = 50) =>
    request<NodeHistoryResponse>(
      withQuery(`/api/nodes/${encodeURIComponent(nodeId)}/history`, {
        workspace_id: workspaceId,
        limit,
      }),
    ),
  snapshot: (snapshotId: string, workspaceId: string) =>
    request<PageSnapshot>(
      withQuery(`/api/snapshots/${encodeURIComponent(snapshotId)}`, {
        workspace_id: workspaceId,
      }),
    ),
  compareCrawls: (workspaceId: string, baseJobId: string, headJobId: string) =>
    request<CompareResponse>(
      withQuery(`/api/workspaces/${encodeURIComponent(workspaceId)}/compare`, {
        base_job_id: baseJobId,
        head_job_id: headJobId,
      }),
    ),

  reviewQueue: (workspaceId: string, query: ReviewQueueQuery = {}) =>
    request<ReviewQueueResponse>(
      withQuery(`/api/workspaces/${encodeURIComponent(workspaceId)}/review-queue`, {
        status: query.status,
        type: query.type,
        method: query.method,
        min_confidence: query.minConfidence,
        max_confidence: query.maxConfidence,
        date_from: query.dateFrom,
        date_to: query.dateTo,
        has_evidence: query.hasEvidence,
        stale_only: query.staleOnly ? true : undefined,
        limit: query.limit,
      }),
    ),
  reviewBatch: (
    workspaceId: string,
    body: {
      edge_ids: string[];
      status?: 'confirmed' | 'unverified' | 'hypothesis' | 'rejected';
      action?: 'confirm' | 'reject' | 'comment';
      comment?: string;
    },
  ) =>
    request<ReviewBatchResponse>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/edges/review-batch`,
      jsonBody(body),
    ),
  edgeReviewHistory: (edgeId: string, workspaceId: string) =>
    request<{ edge_id: string; workspace_id: string | null; events: EdgeReviewEvent[] }>(
      withQuery(`/api/edges/${encodeURIComponent(edgeId)}/review-history`, {
        workspace_id: workspaceId,
      }),
    ),
  metrics: () =>
    request<{ generated_at: string; metrics: SystemInfo['metrics']; notes: string }>('/api/metrics'),

  notes: (workspaceId: string) => request<Note[]>(`/api/workspaces/${encodeURIComponent(workspaceId)}/notes`),
  createNote: (workspaceId: string, body: { body: string; node_id?: string | null }) =>
    request<Note>(`/api/workspaces/${encodeURIComponent(workspaceId)}/notes`, jsonBody(body)),
  updateNote: (noteId: string, body: { body: string }) =>
    request<Note>(`/api/notes/${encodeURIComponent(noteId)}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteNote: (noteId: string) => request<void>(`/api/notes/${encodeURIComponent(noteId)}`, { method: 'DELETE' }),

  collections: (workspaceId: string) =>
    request<Collection[]>(`/api/workspaces/${encodeURIComponent(workspaceId)}/collections`),
  createCollection: (workspaceId: string, body: { name: string; description?: string }) =>
    request<Collection>(`/api/workspaces/${encodeURIComponent(workspaceId)}/collections`, jsonBody(body)),
  deleteCollection: (collectionId: string) =>
    request<void>(`/api/collections/${encodeURIComponent(collectionId)}`, { method: 'DELETE' }),
  addCollectionItem: (collectionId: string, nodeId: string, note?: string) =>
    request<{ collection: Collection }>(
      `/api/collections/${encodeURIComponent(collectionId)}/items`,
      jsonBody({ node_id: nodeId, note }),
    ),
  removeCollectionItem: (collectionId: string, nodeId: string) =>
    request<void>(
      `/api/collections/${encodeURIComponent(collectionId)}/items/${encodeURIComponent(nodeId)}`,
      { method: 'DELETE' },
    ),

  createNode: (workspaceId: string, body: ManualNodeCreate) =>
    request<{ node: NodeDetail['node']; created: boolean; role: string }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/nodes`,
      jsonBody(body),
    ),
  attachNode: (workspaceId: string, nodeId: string) =>
    request<{ workspace_id: string; node_id: string; attached: boolean; role: string }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/nodes/${encodeURIComponent(nodeId)}/attach`,
      { method: 'POST' },
    ),
  createEdge: (workspaceId: string, body: ManualEdgeCreate) =>
    request<{ edge: GraphEdge; created: boolean }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/edges`,
      jsonBody(body),
    ),

  aiAnalyze: (body: { workspace_id: string; node_id: string; save_note: boolean }) =>
    request<AIAnalyzeResult>('/api/ai/analyze', jsonBody(body)),
  aiRelations: (body: { workspace_id: string; node_id: string; apply: boolean }) =>
    request<AIRelationsResult>('/api/ai/relations', jsonBody(body)),

  exportUrl: (workspaceId: string, format: 'json' | 'markdown') =>
    withQuery(`/api/workspaces/${encodeURIComponent(workspaceId)}/export`, { format }),
};
