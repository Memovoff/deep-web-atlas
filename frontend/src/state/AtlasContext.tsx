import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type ReactNode,
} from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ApiError, api, setCsrfToken, setUnauthorizedHandler } from '../api/client';
import type {
  AuthSessionResponse,
  AuthUser,
  Collection,
  CompareResponse,
  CrawlCreate,
  CrawlJob,
  CrawlRerunInput,
  CrawlSchedule,
  CrawlScheduleInput,
  EdgeDetail,
  EdgeStyle,
  GraphResponse,
  ManualEdgeCreate,
  ManualNodeCreate,
  MapViewMode,
  Mode,
  NodeDetail,
  NodeHistoryResponse,
  Note,
  PageSnapshot,
  ReviewBatchResponse,
  ReviewQueueQuery,
  ReviewQueueResponse,
  SystemInfo,
  Theme,
  Workspace,
  WorkspaceRole,
} from '../api/types';
import { computeMapGraph } from '../lib/graphViews';
import { edgeKey } from '../lib/keys';
import { STYLE_TO_EDGE_TYPES } from '../lib/labels';
import type { GraphViewApi } from '../lib/viewApi';
import type { GraphEdge, NodeType } from '../api/types';

export type LeftTab = 'research' | 'layers' | 'review' | 'compare' | 'journal';

export const DEFAULT_FILTERS: GraphFilters = {
  nodeTypes: [],
  edgeStyles: [],
  q: '',
  includeRejected: false,
};

export function hasActiveFilters(filters: GraphFilters, groupByDomain: boolean): boolean {
  return (
    filters.nodeTypes.length > 0 ||
    filters.edgeStyles.length > 0 ||
    filters.q.trim().length > 0 ||
    filters.includeRejected ||
    groupByDomain
  );
}

export type Selection =
  | { kind: 'node'; id: string }
  | { kind: 'edge'; id: string; edgeKey: string; workspaceId: string | null }
  | { kind: 'cluster'; id: string };

export interface GraphFilters {
  nodeTypes: NodeType[];
  edgeStyles: EdgeStyle[];
  q: string;
  includeRejected: boolean;
}

export interface ToastMessage {
  id: number;
  tone: 'info' | 'success' | 'error';
  message: string;
}

export interface LogoutResult {
  status: 'server_revoked' | 'session_expired' | 'failed';
  message?: string;
}

function logoutFailureMessage(error: unknown, scope: 'current' | 'all'): string {
  const all = scope === 'all';
  const unsupported = all
    ? 'Выход на всех устройствах не выполнен: сервер вернул ошибку'
    : 'Выход не выполнен: сервер вернул ошибку';
  const notRevoked = all
    ? 'Сессии на сервере не отозваны. Повторите попытку.'
    : 'Сессия на сервере не отозвана. Повторите попытку.';
  if (error instanceof ApiError) {
    if (error.status === 0) {
      return all
        ? 'Выход на всех устройствах не подтверждён: нет связи с сервером. Сессии на сервере могут оставаться активными. Проверьте соединение и повторите попытку.'
        : 'Выход не подтверждён: нет связи с сервером. Сессия на сервере может оставаться активной. Проверьте соединение и повторите попытку.';
    }
    if (error.status === 403) {
      return all
        ? 'Выход на всех устройствах не выполнен: сервер отклонил запрос (CSRF-токен). Сессии на сервере не отозваны. Повторите попытку или обновите страницу.'
        : 'Выход не выполнен: сервер отклонил запрос (CSRF-токен). Сессия на сервере не отозвана. Повторите попытку или обновите страницу.';
    }
    return `${unsupported} ${error.status}. ${notRevoked}`;
  }
  return all
    ? 'Выход на всех устройствах не подтверждён: запрос не доставлен. Сессии на сервере могут оставаться активными. Проверьте соединение и повторите попытку.'
    : 'Выход не подтверждён: запрос не доставлен. Сессия на сервере может оставаться активной. Проверьте соединение и повторите попытку.';
}

interface AtlasContextValue {
  // authentication & session state
  user: AuthUser | null;
  authLoading: boolean;
  authNotice: string | null;
  registrationEnabled: boolean;
  login: (input: { email: string; password: string }) => Promise<void>;
  registerUser: (input: { email: string; display_name: string; password: string }) => Promise<void>;
  logout: () => Promise<LogoutResult>;
  logoutAll: () => Promise<LogoutResult>;
  changePassword: (input: { current_password: string; new_password: string }) => Promise<void>;
  clearAuthNotice: () => void;
  workspaceRole: WorkspaceRole | null;
  canWrite: boolean;
  canAdmin: boolean;
  canDeleteWorkspace: boolean;
  // system & navigation
  system: SystemInfo | null;
  systemError: string | null;
  workspaces: Workspace[];
  workspacesLoading: boolean;
  refreshSystem: () => Promise<void>;
  refreshWorkspaces: () => Promise<void>;
  createWorkspace: (input: { title: string; query?: string; description?: string }) => Promise<Workspace>;
  deleteWorkspace: (id: string) => Promise<void>;
  openWorkspace: (id: string) => void;
  openGlobal: () => void;
  openLastLocal: () => void;
  lastWorkspaceId: string | null;
  // graph
  mode: Mode;
  workspaceId: string | null;
  workspace: Workspace | null;
  graph: GraphResponse | null;
  mapGraph: GraphResponse | null;
  graphLoading: boolean;
  graphError: string | null;
  refreshGraph: () => void;
  mapView: MapViewMode;
  setMapView: (view: MapViewMode) => void;
  mapHighlight: string;
  setMapHighlight: (query: string) => void;
  comparison: CompareResponse | null;
  comparisonLoading: boolean;
  comparisonError: string | null;
  runComparison: (baseJobId: string, headJobId: string) => Promise<void>;
  clearComparison: () => void;
  filters: GraphFilters;
  toggleNodeType: (type: NodeType) => void;
  toggleEdgeStyle: (style: EdgeStyle) => void;
  setGraphQuery: (q: string) => void;
  setIncludeRejected: (value: boolean) => void;
  resetFilters: () => void;
  activeFilterCount: number;
  groupByDomain: boolean;
  setGroupByDomain: (value: boolean) => void;
  viewRef: MutableRefObject<GraphViewApi | null>;
  // selection & inspector
  selection: Selection | null;
  nodeDetail: NodeDetail | null;
  edgeDetail: EdgeDetail | null;
  detailLoading: boolean;
  detailError: string | null;
  selectNode: (id: string) => void;
  selectEdge: (
    edge: Pick<GraphEdge, 'id' | 'from_node_id' | 'to_node_id' | 'type'> & {
      workspace_id?: string | null;
    },
  ) => void;
  selectCluster: (id: string) => void;
  clearSelection: () => void;
  goBack: () => void;
  canGoBack: boolean;
  focusMode: boolean;
  setFocusMode: (value: boolean) => void;
  reloadDetail: () => void;
  // panels & theme
  leftOpen: boolean;
  rightOpen: boolean;
  leftTab: LeftTab;
  setLeftTab: (tab: LeftTab) => void;
  openLeftTab: (tab: LeftTab) => void;
  toggleLeft: () => void;
  toggleRight: () => void;
  closeLeft: () => void;
  closeRight: () => void;
  theme: Theme;
  toggleTheme: () => void;
  // toasts
  toasts: ToastMessage[];
  notify: (message: string, tone?: ToastMessage['tone']) => void;
  dismissToast: (id: number) => void;
  // crawl
  jobs: CrawlJob[];
  activeJob: CrawlJob | null;
  crawlStarting: boolean;
  crawlPrefill: { url: string; nonce: number } | null;
  prefillCrawl: (url: string) => void;
  consumeCrawlPrefill: () => void;
  startCrawl: (input: CrawlCreate) => Promise<void>;
  rerunCrawl: (jobId: string, input?: CrawlRerunInput) => Promise<void>;
  pauseCrawl: () => Promise<void>;
  resumeCrawl: () => Promise<void>;
  cancelCrawl: () => Promise<void>;
  fetchSchedule: () => Promise<CrawlSchedule | null>;
  saveSchedule: (input: CrawlScheduleInput) => Promise<CrawlSchedule>;
  deleteSchedule: () => Promise<void>;
  runScheduleNow: () => Promise<CrawlJob>;
  fetchReviewQueue: (query?: ReviewQueueQuery) => Promise<ReviewQueueResponse>;
  submitReviewBatch: (body: {
    edge_ids: string[];
    status?: 'confirmed' | 'unverified' | 'hypothesis' | 'rejected';
    action?: 'confirm' | 'reject' | 'comment';
    comment?: string;
  }) => Promise<ReviewBatchResponse>;
  fetchNodeHistory: (nodeId: string, limit?: number) => Promise<NodeHistoryResponse>;
  fetchSnapshot: (snapshotId: string) => Promise<PageSnapshot>;
  // workspace data
  notes: Note[];
  collections: Collection[];
  addNote: (body: string, nodeId?: string | null) => Promise<Note>;
  deleteNote: (id: string) => Promise<void>;
  addCollection: (name: string) => Promise<Collection>;
  deleteCollection: (id: string) => Promise<void>;
  addToCollection: (collectionId: string, nodeId: string) => Promise<void>;
  removeFromCollection: (collectionId: string, nodeId: string) => Promise<void>;
  // graph mutations
  createNode: (input: ManualNodeCreate) => Promise<void>;
  createEdge: (input: ManualEdgeCreate) => Promise<void>;
  attachNode: (nodeId: string) => Promise<void>;
  verifyEdge: (edgeId: string, status: string, note?: string | null) => Promise<void>;
}

const AtlasContext = createContext<AtlasContextValue | null>(null);

const ACTIVE_JOB_STATUSES = new Set(['queued', 'running', 'paused']);

function errorMessage(error: unknown, fallback = 'Не удалось выполнить запрос'): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

function initialTheme(): Theme {
  if (typeof window === 'undefined') return 'day';
  const stored = window.localStorage.getItem('atlas.theme');
  return stored === 'night' ? 'night' : 'day';
}

function readViewport() {
  if (typeof window === 'undefined') return { isMobile: false, isTablet: false };
  const width = window.innerWidth;
  return { isMobile: width < 900, isTablet: width < 1240 };
}

export function AtlasProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();

  // Mode derived from the URL: "/" is the global atlas, "/w/:id" is a local research.
  const match = /^\/w\/([^/]+)\/?$/.exec(location.pathname);
  const workspaceId = match ? decodeURIComponent(match[1]) : null;
  const mode: Mode = workspaceId ? 'local' : 'global';
  const scopeKey = `${mode}:${workspaceId ?? ''}`;

  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [authNotice, setAuthNotice] = useState<string | null>(null);
  const [registrationEnabled, setRegistrationEnabled] = useState(true);
  const authSeq = useRef(0);
  const activeUserId = authUser?.id ?? null;

  const [system, setSystem] = useState<SystemInfo | null>(null);
  const [systemError, setSystemError] = useState<string | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspacesLoading, setWorkspacesLoading] = useState(true);

  // Graph and dossier responses are tagged with the scope they belong to.
  // A response for another workspace/mode is never rendered while the next one
  // is loading, which prevents stale content from flashing across scopes.
  const [graphState, setGraphState] = useState<{
    scopeKey: string;
    data: GraphResponse | null;
    loading: boolean;
    error: string | null;
  }>({ scopeKey: '', data: null, loading: false, error: null });
  const [graphVersion, setGraphVersion] = useState(0);
  const graphSeq = useRef(0);

  const [filters, setFilters] = useState<GraphFilters>(DEFAULT_FILTERS);
  const [groupByDomain, setGroupByDomain] = useState(false);
  const [mapView, setMapViewState] = useState<MapViewMode>('normal');
  const [mapHighlight, setMapHighlight] = useState('');
  const [comparisonState, setComparisonState] = useState<{
    workspaceId: string;
    data: CompareResponse | null;
    loading: boolean;
    error: string | null;
  }>({ workspaceId: '', data: null, loading: false, error: null });
  const viewRef = useRef<GraphViewApi | null>(null);

  const [selection, setSelection] = useState<Selection | null>(null);
  const [history, setHistory] = useState<Selection[]>([]);
  const [detailState, setDetailState] = useState<{
    key: string;
    nodeDetail: NodeDetail | null;
    edgeDetail: EdgeDetail | null;
    loading: boolean;
    error: string | null;
  }>({ key: '', nodeDetail: null, edgeDetail: null, loading: false, error: null });
  const [detailVersion, setDetailVersion] = useState(0);
  const detailSeq = useRef(0);
  const [focusMode, setFocusMode] = useState(true);
  const detailKey = `${scopeKey}|${
    selection
      ? selection.kind === 'edge'
        ? `edge:${selection.id}:${selection.workspaceId ?? ''}`
        : `${selection.kind}:${selection.id}`
      : 'none'
  }`;
  const graphStateMatches = graphState.scopeKey === scopeKey;
  const graph = graphStateMatches ? graphState.data : null;
  const graphLoading = graphStateMatches ? graphState.loading : true;
  const graphError = graphStateMatches ? graphState.error : null;
  const comparisonMatches = Boolean(workspaceId) && comparisonState.workspaceId === workspaceId;
  const comparison = comparisonMatches ? comparisonState.data : null;
  const comparisonLoading = comparisonMatches ? comparisonState.loading : false;
  const comparisonError = comparisonMatches ? comparisonState.error : null;
  const mapGraph = useMemo(
    () => (graph ? computeMapGraph(graph, mapView, comparison) : null),
    [graph, mapView, comparison],
  );
  const detailStateMatches = detailState.key === detailKey;
  const nodeDetail = detailStateMatches ? detailState.nodeDetail : null;
  const edgeDetail = detailStateMatches ? detailState.edgeDetail : null;
  const detailLoading = detailStateMatches
    ? detailState.loading
    : Boolean(selection && selection.kind !== 'cluster');
  const detailError = detailStateMatches ? detailState.error : null;

  const [leftOpen, setLeftOpen] = useState(() => {
    const { isTablet } = readViewport();
    return !isTablet;
  });
  const [rightOpen, setRightOpen] = useState(() => {
    const { isTablet } = readViewport();
    return !isTablet;
  });
  const [leftTab, setLeftTab] = useState<LeftTab>('research');
  const [lastWorkspaceId, setLastWorkspaceId] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem('atlas.lastWorkspace') || null;
    } catch {
      return null;
    }
  });
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const toastSeq = useRef(0);

  const [jobs, setJobs] = useState<CrawlJob[]>([]);
  const [activeJob, setActiveJob] = useState<CrawlJob | null>(null);
  const [crawlStarting, setCrawlStarting] = useState(false);
  const [crawlPrefill, setCrawlPrefill] = useState<{ url: string; nonce: number } | null>(null);
  const [notes, setNotes] = useState<Note[]>([]);
  const [collections, setCollections] = useState<Collection[]>([]);

  const workspace = useMemo(
    () => (workspaceId ? workspaces.find((item) => item.id === workspaceId) ?? null : null),
    [workspaces, workspaceId],
  );

  // ---------------------------------------------------------------- utilities
  const notify = useCallback((message: string, tone: ToastMessage['tone'] = 'info') => {
    const id = ++toastSeq.current;
    setToasts((list) => [...list.slice(-3), { id, tone, message }]);
    window.setTimeout(
      () => setToasts((list) => list.filter((toast) => toast.id !== id)),
      tone === 'error' ? 8000 : 4500,
    );
  }, []);

  const dismissToast = useCallback((id: number) => {
    setToasts((list) => list.filter((toast) => toast.id !== id));
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.documentElement.style.colorScheme = theme === 'night' ? 'dark' : 'light';
    try {
      window.localStorage.setItem('atlas.theme', theme);
    } catch {
      // Storage may be unavailable (private mode); theme still applies for this session.
    }
  }, [theme]);

  const refreshSystem = useCallback(async () => {
    try {
      const info = await api.system();
      setSystem(info);
      setSystemError(null);
    } catch (error) {
      setSystemError(errorMessage(error, 'Не удалось получить состояние системы'));
    }
  }, []);

  const refreshWorkspaces = useCallback(async () => {
    setWorkspacesLoading(true);
    try {
      const list = await api.workspaces();
      setWorkspaces(list);
    } catch (error) {
      notify(errorMessage(error, 'Не удалось загрузить список исследований'), 'error');
    } finally {
      setWorkspacesLoading(false);
    }
  }, [notify]);

  const refreshGraph = useCallback(() => setGraphVersion((value) => value + 1), []);

  const clearComparison = useCallback(() => {
    setComparisonState({ workspaceId: workspaceId ?? '', data: null, loading: false, error: null });
  }, [workspaceId]);

  const setMapView = useCallback(
    (view: MapViewMode) => {
      setMapViewState(view);
      // Switching graph view returns to the normal sheet; comparison is an
      // overlay of the normal sheet and is cleared explicitly or by a view change.
      setComparisonState((current) =>
        current.data || current.loading || current.error
          ? { ...current, data: null, loading: false, error: null }
          : current,
      );
    },
    [],
  );

  const runComparison = useCallback(
    async (baseJobId: string, headJobId: string) => {
      if (!workspaceId) return;
      const targetWorkspace = workspaceId;
      setComparisonState({ workspaceId: targetWorkspace, data: null, loading: true, error: null });
      try {
        const data = await api.compareCrawls(targetWorkspace, baseJobId, headJobId);
        setComparisonState({ workspaceId: targetWorkspace, data, loading: false, error: null });
        setMapViewState('normal');
        setMapHighlight('');
      } catch (error) {
        const message = errorMessage(error, 'Не удалось сравнить обходы');
        setComparisonState({ workspaceId: targetWorkspace, data: null, loading: false, error: message });
        notify(message, 'error');
      }
    },
    [notify, workspaceId],
  );

  // ------------------------------------------------------------- graph loading
  useEffect(() => {
    if (!activeUserId) {
      graphSeq.current += 1;
      setGraphState({ scopeKey: '', data: null, loading: false, error: null });
      return;
    }
    const seq = ++graphSeq.current;
    setGraphState((previous) => ({
      scopeKey,
      // Same scope (filter/version refresh): keep the sheet until the new one
      // arrives. New scope: drop the previous workspace's graph immediately.
      data: previous.scopeKey === scopeKey ? previous.data : null,
      loading: true,
      error: null,
    }));
    const edgeTypes = filters.edgeStyles.length
      ? filters.edgeStyles.flatMap((style) => STYLE_TO_EDGE_TYPES[style] ?? [])
      : undefined;
    api
      .graph({
        mode,
        workspaceId,
        nodeTypes: filters.nodeTypes,
        edgeTypes,
        q: filters.q,
        group: groupByDomain,
        includeRejected: filters.includeRejected,
      })
      .then((result) => {
        if (seq !== graphSeq.current) return;
        setGraphState({ scopeKey, data: result, loading: false, error: null });
      })
      .catch((error) => {
        if (seq !== graphSeq.current) return;
        setGraphState({
          scopeKey,
          data: null,
          loading: false,
          error: errorMessage(error, 'Не удалось построить граф'),
        });
      });
  }, [scopeKey, mode, workspaceId, filters, groupByDomain, graphVersion, activeUserId]);

  // Reset selection & panels when the research scope changes.
  const previousScope = useRef<string>('');
  useEffect(() => {
    if (!activeUserId) return;
    if (previousScope.current === scopeKey) return;
    previousScope.current = scopeKey;
    setSelection(null);
    setHistory([]);
    setActiveJob(null);
    setJobs([]);
    setNotes([]);
    setCollections([]);
    setFilters(DEFAULT_FILTERS);
    setGroupByDomain(false);
    setMapViewState('normal');
    setMapHighlight('');
    setComparisonState({ workspaceId: '', data: null, loading: false, error: null });
    const { isTablet } = readViewport();
    if (isTablet) {
      setLeftOpen(false);
      setRightOpen(false);
    }
    if (workspaceId) {
      setLastWorkspaceId(workspaceId);
      try {
        window.localStorage.setItem('atlas.lastWorkspace', workspaceId);
      } catch {
        // ignore
      }
    }
  }, [scopeKey, workspaceId, activeUserId]);

  // ------------------------------------------------------------ workspace data
  const workspaceSeq = useRef(0);
  useEffect(() => {
    if (!activeUserId) {
      workspaceSeq.current += 1;
      return;
    }
    if (mode !== 'local' || !workspaceId) return;
    const seq = ++workspaceSeq.current;
    (async () => {
      try {
        const [jobList, noteList, collectionList] = await Promise.all([
          api.listJobs(workspaceId),
          api.notes(workspaceId),
          api.collections(workspaceId),
        ]);
        if (seq !== workspaceSeq.current) return;
        setJobs(jobList);
        setNotes(noteList);
        setCollections(collectionList);
        const active = jobList.find((job) => ACTIVE_JOB_STATUSES.has(job.status));
        if (active) {
          try {
            const full = await api.job(active.id);
            if (seq === workspaceSeq.current) setActiveJob(full);
          } catch {
            // Job monitor is optional; the list remains visible.
          }
        }
      } catch {
        // Workspace may not exist yet (404); the graph error state explains it.
      }
    })();
  }, [mode, workspaceId, graphVersion, activeUserId]);

  // ------------------------------------------------------------------ crawling
  const finishedJobsHandled = useRef<Set<string>>(new Set());
  const activeJobId =
    activeJob && ACTIVE_JOB_STATUSES.has(activeJob.status) ? activeJob.id : null;

  const resetDataState = useCallback(() => {
    graphSeq.current += 1;
    workspaceSeq.current += 1;
    detailSeq.current += 1;
    previousScope.current = '';
    finishedJobsHandled.current.clear();
    setSystem(null);
    setSystemError(null);
    setWorkspaces([]);
    setWorkspacesLoading(true);
    setGraphState({ scopeKey: '', data: null, loading: false, error: null });
    setFilters(DEFAULT_FILTERS);
    setGroupByDomain(false);
    setMapViewState('normal');
    setMapHighlight('');
    setComparisonState({ workspaceId: '', data: null, loading: false, error: null });
    setSelection(null);
    setHistory([]);
    setDetailState({ key: '', nodeDetail: null, edgeDetail: null, loading: false, error: null });
    setJobs([]);
    setActiveJob(null);
    setNotes([]);
    setCollections([]);
    setCrawlPrefill(null);
    setToasts([]);
    setLastWorkspaceId(null);
    try {
      window.localStorage.removeItem('atlas.lastWorkspace');
    } catch {
      // ignore storage failures
    }
  }, []);

  const applyAuthSession = useCallback((data: AuthSessionResponse) => {
    setCsrfToken(data.csrf_token);
    setRegistrationEnabled(data.registration_enabled);
    setAuthUser(data.user);
    setAuthLoading(false);
    setAuthNotice(null);
  }, []);

  useEffect(() => {
    const seq = ++authSeq.current;
    api
      .authMe()
      .then((data) => {
        if (seq !== authSeq.current) return;
        applyAuthSession(data);
      })
      .catch((error) => {
        if (seq !== authSeq.current) return;
        setCsrfToken(null);
        setAuthUser(null);
        setRegistrationEnabled(true);
        setAuthNotice(
          error instanceof ApiError && error.status === 401
            ? null
            : errorMessage(error, 'Не удалось проверить сессию'),
        );
        setAuthLoading(false);
      });
  }, [applyAuthSession]);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      authSeq.current += 1;
      setCsrfToken(null);
      setAuthUser(null);
      setAuthLoading(false);
      setAuthNotice('Сессия истекла. Войдите снова.');
      resetDataState();
    });
    return () => setUnauthorizedHandler(null);
  }, [resetDataState]);

  useEffect(() => {
    if (!activeUserId) return;
    void refreshSystem();
    void refreshWorkspaces();
  }, [activeUserId, refreshSystem, refreshWorkspaces]);

  const finishLogout = useCallback(() => {
    authSeq.current += 1;
    setCsrfToken(null);
    setAuthUser(null);
    setAuthLoading(false);
    setAuthNotice(null);
    resetDataState();
  }, [resetDataState]);

  const login = useCallback(
    async (input: { email: string; password: string }) => {
      const data = await api.login(input);
      resetDataState();
      applyAuthSession(data);
    },
    [applyAuthSession, resetDataState],
  );

  const registerUser = useCallback(
    async (input: { email: string; display_name: string; password: string }) => {
      const data = await api.register(input);
      resetDataState();
      applyAuthSession(data);
    },
    [applyAuthSession, resetDataState],
  );

  const logout = useCallback(async (): Promise<LogoutResult> => {
    try {
      await api.logout();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        // The 401 handler already cleared local auth/data and set the expiry notice.
        return { status: 'session_expired' };
      }
      return { status: 'failed', message: logoutFailureMessage(error, 'current') };
    }
    finishLogout();
    return { status: 'server_revoked' };
  }, [finishLogout]);

  const logoutAll = useCallback(async (): Promise<LogoutResult> => {
    try {
      await api.logoutAll();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setAuthNotice(
          'Текущая сессия уже недействительна. Выход на всех устройствах не подтверждён: войдите снова, чтобы завершить остальные сессии.',
        );
        return { status: 'session_expired' };
      }
      return { status: 'failed', message: logoutFailureMessage(error, 'all') };
    }
    finishLogout();
    return { status: 'server_revoked' };
  }, [finishLogout]);

  const changePassword = useCallback(
    async (input: { current_password: string; new_password: string }) => {
      const data = await api.changePassword(input);
      setCsrfToken(data.csrf_token);
      setAuthUser(data.user);
      setAuthLoading(false);
      setAuthNotice(null);
    },
    [],
  );

  const clearAuthNotice = useCallback(() => setAuthNotice(null), []);

  const workspaceRole: WorkspaceRole | null =
    mode === 'local' && workspace ? workspace.role : null;
  const canWrite =
    mode === 'global' ? true : workspace ? workspace.role !== 'viewer' : false;
  const canAdmin =
    mode === 'local' && workspace ? workspace.role === 'owner' || workspace.role === 'admin' : false;
  const canDeleteWorkspace = mode === 'local' && workspace?.role === 'owner';

  useEffect(() => {
    if (!activeJobId || !activeUserId) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const job = await api.job(activeJobId);
        if (cancelled) return;
        setActiveJob(job);
        setJobs((list) => {
          const summary = { ...job };
          const index = list.findIndex((item) => item.id === job.id);
          if (index === -1) return [summary, ...list];
          const next = [...list];
          next[index] = { ...next[index], ...summary };
          return next;
        });
        if (!ACTIVE_JOB_STATUSES.has(job.status) && !finishedJobsHandled.current.has(job.id)) {
          finishedJobsHandled.current.add(job.id);
          setGraphVersion((value) => value + 1);
          void refreshWorkspaces();
          if (job.status === 'completed') {
            notify(
              `Обход завершён: загружено ${job.pages_fetched} стр., ошибок ${job.pages_failed}, пропущено ${job.pages_skipped}.`,
              'success',
            );
          } else if (job.status === 'failed') {
            notify(job.error || 'Обход завершился ошибкой', 'error');
          }
        }
      } catch {
        // Polling errors are transient; the next tick retries.
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [activeJobId, activeUserId, notify, refreshWorkspaces]);

  const startCrawl = useCallback(
    async (input: CrawlCreate) => {
      if (!workspaceId) return;
      setCrawlStarting(true);
      try {
        const created = await api.startCrawl(workspaceId, input);
        finishedJobsHandled.current.delete(created.id);
        let full = created;
        try {
          full = await api.job(created.id);
        } catch {
          // Keep the creation payload if the follow-up request fails.
        }
        setActiveJob(full);
        setJobs((list) => [full, ...list.filter((item) => item.id !== full.id)]);
        notify(
          created.queue === 'redis'
            ? 'Обход поставлен в очередь Redis — его выполнит отдельный обработчик.'
            : 'Обход запущен во встроенном обработчике. Карта обновится по завершении.',
          'info',
        );
      } catch (error) {
        notify(errorMessage(error, 'Не удалось запустить обход'), 'error');
        throw error;
      } finally {
        setCrawlStarting(false);
      }
    },
    [notify, workspaceId],
  );

  const rerunCrawl = useCallback(
    async (jobId: string, input?: CrawlRerunInput) => {
      setCrawlStarting(true);
      try {
        const created = await api.rerunJob(jobId, input);
        finishedJobsHandled.current.delete(created.id);
        let full = created;
        try {
          full = await api.job(created.id);
        } catch {
          // Keep creation payload if follow-up request fails.
        }
        setActiveJob(full);
        setJobs((list) => [full, ...list.filter((item) => item.id !== full.id)]);
        notify(
          created.queue === 'redis'
            ? 'Повторный обход поставлен в очередь Redis.'
            : 'Повторный обход запущен. Карта обновится по завершении.',
          'info',
        );
      } catch (error) {
        notify(errorMessage(error, 'Не удалось повторить обход'), 'error');
        throw error;
      } finally {
        setCrawlStarting(false);
      }
    },
    [notify],
  );

  const fetchSchedule = useCallback(async () => {
    if (!workspaceId) return null;
    return api.schedule(workspaceId);
  }, [workspaceId]);

  const saveSchedule = useCallback(
    async (input: CrawlScheduleInput) => {
      if (!workspaceId) throw new Error('Не выбрано исследование');
      return api.saveSchedule(workspaceId, input);
    },
    [workspaceId],
  );

  const deleteSchedule = useCallback(async () => {
    if (!workspaceId) return;
    await api.deleteSchedule(workspaceId);
  }, [workspaceId]);

  const runScheduleNow = useCallback(async () => {
    if (!workspaceId) throw new Error('Не выбрано исследование');
    const created = await api.runScheduleNow(workspaceId);
    finishedJobsHandled.current.delete(created.id);
    let full = created;
    try {
      full = await api.job(created.id);
    } catch {
      // Keep creation payload if follow-up request fails.
    }
    setActiveJob(full);
    setJobs((list) => [full, ...list.filter((item) => item.id !== full.id)]);
    notify('Ручной запуск по расписанию создан.', 'info');
    return full;
  }, [notify, workspaceId]);

  const fetchReviewQueue = useCallback(
    async (query: ReviewQueueQuery = {}) => {
      if (!workspaceId) throw new Error('Не выбрано исследование');
      return api.reviewQueue(workspaceId, query);
    },
    [workspaceId],
  );

  const submitReviewBatch = useCallback(
    async (body: {
      edge_ids: string[];
      status?: 'confirmed' | 'unverified' | 'hypothesis' | 'rejected';
      action?: 'confirm' | 'reject' | 'comment';
      comment?: string;
    }) => {
      if (!workspaceId) throw new Error('Не выбрано исследование');
      const result = await api.reviewBatch(workspaceId, body);
      setGraphVersion((value) => value + 1);
      setDetailVersion((value) => value + 1);
      void refreshWorkspaces();
      return result;
    },
    [refreshWorkspaces, workspaceId],
  );

  const fetchNodeHistory = useCallback(
    async (nodeId: string, limit = 50) => {
      if (!workspaceId) throw new Error('История доступна в локальном исследовании');
      return api.nodeHistory(nodeId, workspaceId, limit);
    },
    [workspaceId],
  );

  const fetchSnapshot = useCallback(
    async (snapshotId: string) => {
      if (!workspaceId) throw new Error('Снимок доступен в локальном исследовании');
      return api.snapshot(snapshotId, workspaceId);
    },
    [workspaceId],
  );

  const prefillCrawl = useCallback(
    (url: string) => {
      setCrawlPrefill({ url, nonce: Date.now() });
      setLeftTab('research');
      setLeftOpen(true);
      if (readViewport().isTablet) setRightOpen(false);
    },
    [],
  );

  const consumeCrawlPrefill = useCallback(() => setCrawlPrefill(null), []);

  const pauseCrawl = useCallback(async () => {
    if (!activeJob) return;
    try {
      await api.pauseJob(activeJob.id);
      setActiveJob(await api.job(activeJob.id));
      notify('Обход приостановлен. Уже загруженные страницы сохранены.', 'info');
    } catch (error) {
      notify(errorMessage(error, 'Не удалось приостановить обход'), 'error');
    }
  }, [activeJob, notify]);

  const resumeCrawl = useCallback(async () => {
    if (!activeJob) return;
    try {
      await api.resumeJob(activeJob.id);
      setActiveJob(await api.job(activeJob.id));
      notify('Обход продолжен.', 'info');
    } catch (error) {
      notify(errorMessage(error, 'Не удалось продолжить обход'), 'error');
    }
  }, [activeJob, notify]);

  const cancelCrawl = useCallback(async () => {
    if (!activeJob) return;
    try {
      await api.cancelJob(activeJob.id);
      const job = await api.job(activeJob.id);
      setActiveJob(job);
      notify('Обход отменён.', 'info');
      setGraphVersion((value) => value + 1);
      void refreshWorkspaces();
    } catch (error) {
      notify(errorMessage(error, 'Не удалось отменить обход'), 'error');
    }
  }, [activeJob, notify, refreshWorkspaces]);

  // -------------------------------------------------------- selection & detail
  const focusModeRef = useRef(focusMode);
  focusModeRef.current = focusMode;

  const applySelection = useCallback(
    (next: Selection | null, recordHistory = true) => {
      if (selection && next && selection.kind === next.kind && selection.id === next.id) {
        setRightOpen(true);
        if (readViewport().isTablet) setLeftOpen(false);
        return;
      }
      if (recordHistory && selection) {
        setHistory((stack) => [...stack.slice(-29), selection]);
      }
      setSelection(next);
      if (next) {
        setRightOpen(true);
        if (readViewport().isTablet) setLeftOpen(false);
      }
    },
    [selection],
  );

  const selectNode = useCallback(
    (id: string) => {
      applySelection({ kind: 'node', id });
      // Leaving grouped view when the exact node is not on the sheet is handled by the dossier.
      if (focusModeRef.current) viewRef.current?.focusNode(id);
    },
    [applySelection],
  );
  const selectEdge = useCallback(
    (
      edge: Pick<GraphEdge, 'id' | 'from_node_id' | 'to_node_id' | 'type'> & {
        workspace_id?: string | null;
      },
    ) => {
      // Local mode is bound to the route workspace; global mode uses the
      // selected edge's own workspace id (never an arbitrary fallback).
      const edgeWorkspaceId =
        mode === 'local' && workspaceId ? workspaceId : (edge.workspace_id ?? null);
      applySelection({
        kind: 'edge',
        id: edge.id,
        edgeKey: edgeKey(edge),
        workspaceId: edgeWorkspaceId,
      });
      if (focusModeRef.current) viewRef.current?.focusPair(edge.from_node_id, edge.to_node_id);
    },
    [applySelection, mode, workspaceId],
  );
  const selectCluster = useCallback(
    (id: string) => {
      applySelection({ kind: 'cluster', id });
      if (focusModeRef.current) viewRef.current?.focusNode(id);
    },
    [applySelection],
  );
  const clearSelection = useCallback(() => applySelection(null, false), [applySelection]);
  const goBack = useCallback(() => {
    setHistory((stack) => {
      if (!stack.length) return stack;
      const previous = stack[stack.length - 1];
      setSelection(previous);
      if (readViewport().isTablet) setLeftOpen(false);
      return stack.slice(0, -1);
    });
  }, []);
  const reloadDetail = useCallback(() => setDetailVersion((value) => value + 1), []);

  useEffect(() => {
    if (!activeUserId) {
      detailSeq.current += 1;
      setDetailState({
        key: '',
        nodeDetail: null,
        edgeDetail: null,
        loading: false,
        error: null,
      });
      return;
    }
    if (!selection || selection.kind === 'cluster') {
      detailSeq.current += 1;
      setDetailState({
        key: detailKey,
        nodeDetail: null,
        edgeDetail: null,
        loading: false,
        error: null,
      });
      return;
    }
    const seq = ++detailSeq.current;
    setDetailState({
      key: detailKey,
      nodeDetail: null,
      edgeDetail: null,
      loading: true,
      error: null,
    });
    const edgeWorkspaceId =
      selection.kind === 'edge'
        ? (selection.workspaceId ?? (mode === 'local' ? workspaceId : null))
        : null;
    const request =
      selection.kind === 'node'
        ? api.nodeDetail(selection.id, mode === 'local' ? workspaceId : null).then((detail) => {
            if (seq !== detailSeq.current) return;
            setDetailState({
              key: detailKey,
              nodeDetail: detail,
              edgeDetail: null,
              loading: false,
              error: null,
            });
          })
        : edgeWorkspaceId
          ? api.edgeDetail(selection.id, edgeWorkspaceId).then((detail) => {
              if (seq !== detailSeq.current) return;
              setDetailState({
                key: detailKey,
                nodeDetail: null,
                edgeDetail: detail,
                loading: false,
                error: null,
              });
            })
          : Promise.reject(new ApiError(422, 'Для связи нужен workspace_id'));
    request.catch((error) => {
      if (seq !== detailSeq.current) return;
      setDetailState({
        key: detailKey,
        nodeDetail: null,
        edgeDetail: null,
        loading: false,
        error: errorMessage(error, 'Не удалось загрузить объект'),
      });
    });
  }, [selection, mode, workspaceId, detailVersion, detailKey, activeUserId]);

  // ----------------------------------------------------------------- workspace
  const createWorkspace = useCallback(
    async (input: { title: string; query?: string; description?: string }) => {
      const created = await api.createWorkspace(input);
      await refreshWorkspaces();
      navigate(`/w/${encodeURIComponent(created.id)}`);
      notify('Исследование создано. Добавьте стартовый URL и запустите обход.', 'success');
      return created;
    },
    [navigate, notify, refreshWorkspaces],
  );

  const deleteWorkspace = useCallback(
    async (id: string) => {
      try {
        await api.deleteWorkspace(id);
        await refreshWorkspaces();
        if (workspaceId === id) navigate('/');
        notify('Исследование удалено.', 'success');
      } catch (error) {
        notify(errorMessage(error, 'Не удалось удалить исследование'), 'error');
      }
    },
    [navigate, notify, refreshWorkspaces, workspaceId],
  );

  const openWorkspace = useCallback(
    (id: string) => {
      navigate(`/w/${encodeURIComponent(id)}`);
      if (readViewport().isTablet) {
        setLeftOpen(false);
        setRightOpen(false);
      }
    },
    [navigate],
  );

  const openGlobal = useCallback(() => {
    navigate('/');
    if (readViewport().isTablet) {
      setLeftOpen(false);
      setRightOpen(false);
    }
  }, [navigate]);

  const workspacesRef = useRef(workspaces);
  workspacesRef.current = workspaces;

  const openLastLocal = useCallback(() => {
    const list = workspacesRef.current;
    const preferred = lastWorkspaceId ? list.find((item) => item.id === lastWorkspaceId) : undefined;
    const fallback =
      preferred ?? list.find((item) => !item.is_demo) ?? list.find((item) => item.is_demo);
    if (fallback) {
      navigate(`/w/${encodeURIComponent(fallback.id)}`);
      return;
    }
    setLeftOpen(true);
    setLeftTab('research');
    notify('Локальных исследований пока нет — создайте первое в журнале слева.', 'info');
  }, [lastWorkspaceId, navigate, notify]);

  // --------------------------------------------------------------------- notes
  const addNote = useCallback(
    async (body: string, nodeId?: string | null) => {
      if (!workspaceId) throw new Error('Не выбрано исследование');
      const note = await api.createNote(workspaceId, { body, node_id: nodeId ?? null });
      setNotes((list) => [note, ...list]);
      if (nodeId && selection?.kind === 'node' && selection.id === nodeId) reloadDetail();
      setGraphVersion((value) => value + 1);
      void refreshWorkspaces();
      notify('Заметка сохранена.', 'success');
      return note;
    },
    [notify, refreshWorkspaces, reloadDetail, selection, workspaceId],
  );

  const deleteNote = useCallback(
    async (id: string) => {
      try {
        await api.deleteNote(id);
        const removed = notes.find((note) => note.id === id);
        setNotes((list) => list.filter((note) => note.id !== id));
        if (removed?.node_id && selection?.kind === 'node' && selection.id === removed.node_id) {
          reloadDetail();
        }
        void refreshWorkspaces();
        notify('Заметка удалена.', 'info');
      } catch (error) {
        notify(errorMessage(error, 'Не удалось удалить заметку'), 'error');
      }
    },
    [notes, notify, refreshWorkspaces, reloadDetail, selection],
  );

  // --------------------------------------------------------------- collections
  const addCollection = useCallback(
    async (name: string) => {
      if (!workspaceId) throw new Error('Не выбрано исследование');
      const collection = await api.createCollection(workspaceId, { name });
      setCollections((list) => [...list, collection]);
      void refreshWorkspaces();
      notify(`Коллекция «${collection.name}» создана.`, 'success');
      return collection;
    },
    [notify, refreshWorkspaces, workspaceId],
  );

  const deleteCollection = useCallback(
    async (id: string) => {
      try {
        await api.deleteCollection(id);
        setCollections((list) => list.filter((item) => item.id !== id));
        if (selection?.kind === 'node') reloadDetail();
        void refreshWorkspaces();
        notify('Коллекция удалена.', 'info');
      } catch (error) {
        notify(errorMessage(error, 'Не удалось удалить коллекцию'), 'error');
      }
    },
    [notify, refreshWorkspaces, reloadDetail, selection],
  );

  const addToCollection = useCallback(
    async (collectionId: string, nodeId: string) => {
      try {
        const result = await api.addCollectionItem(collectionId, nodeId);
        setCollections((list) =>
          list.map((item) => (item.id === collectionId ? result.collection : item)),
        );
        if (selection?.kind === 'node' && selection.id === nodeId) reloadDetail();
        notify('Узел добавлен в коллекцию.', 'success');
      } catch (error) {
        notify(errorMessage(error, 'Не удалось добавить узел в коллекцию'), 'error');
      }
    },
    [notify, reloadDetail, selection],
  );

  const removeFromCollection = useCallback(
    async (collectionId: string, nodeId: string) => {
      try {
        await api.removeCollectionItem(collectionId, nodeId);
        setCollections((list) =>
          list.map((item) =>
            item.id === collectionId
              ? { ...item, items: item.items.filter((entry) => entry.node_id !== nodeId) }
              : item,
          ),
        );
        if (selection?.kind === 'node' && selection.id === nodeId) reloadDetail();
        notify('Узел удалён из коллекции.', 'info');
      } catch (error) {
        notify(errorMessage(error, 'Не удалось удалить узел из коллекции'), 'error');
      }
    },
    [notify, reloadDetail, selection],
  );

  // ------------------------------------------------------------ graph mutations
  const createNode = useCallback(
    async (input: ManualNodeCreate) => {
      if (!workspaceId) return;
      try {
        const result = await api.createNode(workspaceId, input);
        setGraphVersion((value) => value + 1);
        void refreshWorkspaces();
        selectNode(result.node.id);
        notify(
          result.created
            ? `Узел «${result.node.title}» добавлен в исследование.`
            : `Узел «${result.node.title}» уже существовал и привязан к исследованию.`,
          'success',
        );
      } catch (error) {
        notify(errorMessage(error, 'Не удалось создать узел'), 'error');
        throw error;
      }
    },
    [notify, refreshWorkspaces, selectNode, workspaceId],
  );

  const createEdge = useCallback(
    async (input: ManualEdgeCreate) => {
      if (!workspaceId) return;
      try {
        const result = await api.createEdge(workspaceId, input);
        setGraphVersion((value) => value + 1);
        void refreshWorkspaces();
        selectEdge(result.edge);
        notify(
          result.created
            ? 'Связь добавлена. У неё есть источник и метод «вручную».'
            : 'Такая связь с тем же источником уже существует.',
          result.created ? 'success' : 'info',
        );
      } catch (error) {
        notify(errorMessage(error, 'Не удалось создать связь'), 'error');
        throw error;
      }
    },
    [notify, refreshWorkspaces, selectEdge, workspaceId],
  );

  const attachNode = useCallback(
    async (nodeId: string) => {
      if (!workspaceId) return;
      try {
        const result = await api.attachNode(workspaceId, nodeId);
        setGraphVersion((value) => value + 1);
        void refreshWorkspaces();
        notify(
          result.attached
            ? 'Узел добавлен в исследование — теперь его можно связать с другими.'
            : 'Узел уже присутствует в этом исследовании.',
          result.attached ? 'success' : 'info',
        );
        selectNode(nodeId);
      } catch (error) {
        notify(errorMessage(error, 'Не удалось добавить узел из атласа'), 'error');
      }
    },
    [notify, refreshWorkspaces, selectNode, workspaceId],
  );

  const verifyEdge = useCallback(
    async (edgeId: string, status: string, note?: string | null) => {
      const targetWorkspaceId =
        selection?.kind === 'edge' && selection.id === edgeId
          ? selection.workspaceId
          : mode === 'local'
            ? workspaceId
            : null;
      try {
        if (!targetWorkspaceId) {
          throw new ApiError(422, 'Для связи нужен workspace_id');
        }
        await api.updateEdge(edgeId, targetWorkspaceId, {
          verification_status: status,
          note: note || undefined,
        });
        setGraphVersion((value) => value + 1);
        reloadDetail();
        void refreshWorkspaces();
        notify('Статус проверки связи обновлён.', 'success');
      } catch (error) {
        notify(errorMessage(error, 'Не удалось изменить статус связи'), 'error');
        throw error;
      }
    },
    [mode, notify, refreshWorkspaces, reloadDetail, selection, workspaceId],
  );

  // ------------------------------------------------------------------ filters
  const toggleNodeType = useCallback((type: NodeType) => {
    setFilters((current) => {
      const exists = current.nodeTypes.includes(type);
      return {
        ...current,
        nodeTypes: exists
          ? current.nodeTypes.filter((item) => item !== type)
          : [...current.nodeTypes, type],
      };
    });
  }, []);

  const toggleEdgeStyle = useCallback((style: EdgeStyle) => {
    setFilters((current) => {
      const exists = current.edgeStyles.includes(style);
      return {
        ...current,
        edgeStyles: exists
          ? current.edgeStyles.filter((item) => item !== style)
          : [...current.edgeStyles, style],
      };
    });
  }, []);

  const setGraphQuery = useCallback((q: string) => {
    setFilters((current) => ({ ...current, q }));
  }, []);

  const setIncludeRejected = useCallback((value: boolean) => {
    setFilters((current) => ({ ...current, includeRejected: value }));
  }, []);

  const resetFilters = useCallback(() => {
    setFilters(DEFAULT_FILTERS);
    setGroupByDomain(false);
  }, []);

  const activeFilterCount = hasActiveFilters(filters, groupByDomain) ? 1 : 0;

  const toggleLeft = useCallback(() => {
    setLeftOpen((value) => {
      const next = !value;
      if (next && readViewport().isTablet) setRightOpen(false);
      return next;
    });
  }, []);
  const toggleRight = useCallback(() => {
    setRightOpen((value) => {
      const next = !value;
      if (next && readViewport().isTablet) setLeftOpen(false);
      return next;
    });
  }, []);
  const closeLeft = useCallback(() => setLeftOpen(false), []);
  const closeRight = useCallback(() => setRightOpen(false), []);
  const openLeftTab = useCallback((tab: LeftTab) => {
    setLeftTab(tab);
    setLeftOpen(true);
    if (readViewport().isTablet) setRightOpen(false);
  }, []);
  const toggleTheme = useCallback(() => setTheme((value) => (value === 'day' ? 'night' : 'day')), []);

  const value: AtlasContextValue = {
    user: authUser,
    authLoading,
    authNotice,
    registrationEnabled,
    login,
    registerUser,
    logout,
    logoutAll,
    changePassword,
    clearAuthNotice,
    workspaceRole,
    canWrite,
    canAdmin,
    canDeleteWorkspace,
    system,
    systemError,
    workspaces,
    workspacesLoading,
    refreshSystem,
    refreshWorkspaces,
    createWorkspace,
    deleteWorkspace,
    openWorkspace,
    openGlobal,
    openLastLocal,
    lastWorkspaceId,
    mode,
    workspaceId,
    workspace,
    graph,
    mapGraph,
    graphLoading,
    graphError,
    refreshGraph,
    mapView,
    setMapView,
    mapHighlight,
    setMapHighlight,
    comparison,
    comparisonLoading,
    comparisonError,
    runComparison,
    clearComparison,
    filters,
    toggleNodeType,
    toggleEdgeStyle,
    setGraphQuery,
    setIncludeRejected,
    resetFilters,
    activeFilterCount,
    groupByDomain,
    setGroupByDomain,
    viewRef,
    selection,
    nodeDetail,
    edgeDetail,
    detailLoading,
    detailError,
    selectNode,
    selectEdge,
    selectCluster,
    clearSelection,
    goBack,
    canGoBack: history.length > 0,
    focusMode,
    setFocusMode,
    reloadDetail,
    leftOpen,
    rightOpen,
    leftTab,
    setLeftTab,
    openLeftTab,
    toggleLeft,
    toggleRight,
    closeLeft,
    closeRight,
    theme,
    toggleTheme,
    toasts,
    notify,
    dismissToast,
    jobs,
    activeJob,
    crawlStarting,
    crawlPrefill,
    prefillCrawl,
    consumeCrawlPrefill,
    startCrawl,
    rerunCrawl,
    pauseCrawl,
    resumeCrawl,
    cancelCrawl,
    fetchSchedule,
    saveSchedule,
    deleteSchedule,
    runScheduleNow,
    fetchReviewQueue,
    submitReviewBatch,
    fetchNodeHistory,
    fetchSnapshot,
    notes,
    collections,
    addNote,
    deleteNote,
    addCollection,
    deleteCollection,
    addToCollection,
    removeFromCollection,
    createNode,
    createEdge,
    attachNode,
    verifyEdge,
  };

  return <AtlasContext.Provider value={value}>{children}</AtlasContext.Provider>;
}

export function useAtlas(): AtlasContextValue {
  const context = useContext(AtlasContext);
  if (!context) throw new Error('useAtlas must be used inside AtlasProvider');
  return context;
}
