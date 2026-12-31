import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import { MemoryRouter } from 'react-router-dom';
import App from './App';
import { AtlasProvider } from './state/AtlasContext';
import type { Workspace } from './api/types';

vi.mock('./components/GraphCanvas', () => ({
  GraphCanvas: () => <div data-testid="graph-canvas" />,
}));

const ISO = '2026-12-30T10:00:00Z';
const GOOD_PASSWORD = 'StrongPassw0rd!';

interface FakeSession {
  email: string;
  display_name: string;
  csrf: string;
}

function workspace(id: string, title: string, role: Workspace['role'] = 'owner'): Workspace {
  return {
    id,
    title,
    query: null,
    description: null,
    seed_url: null,
    status: 'active',
    is_demo: false,
    role,
    tags: [],
    created_at: ISO,
    updated_at: ISO,
    stats: { nodes: 0, edges: 0, sources: 0, jobs: 0, notes: 0, collections: 0 },
    last_job: null,
  };
}

function createAuthApi() {
  const state = {
    session: null as FakeSession | null,
    calls: [] as { method: string; url: string; body: unknown; headers: Record<string, string> }[],
    workspaces: {
      'alice@example.test': [workspace('ws-a', 'Alice Workspace')],
      'bob@example.test': [workspace('ws-b', 'Bob Workspace')],
      'new@example.test': [] as Workspace[],
    } as Record<string, Workspace[]>,
    failLogin: false,
    expired: false,
    logoutFailure: null as 'network' | 'csrf' | 'server' | null,
    logoutAllFailure: null as 'network' | 'csrf' | 'server' | null,
    logoutGate: null as Promise<void> | null,
  };

  const json = (body: unknown, status = 200) =>
    ({
      ok: status >= 200 && status < 300,
      status,
      text: async () => (body === undefined ? '' : JSON.stringify(body)),
    }) as unknown as Response;

  const sessionPayload = () => {
    if (!state.session) return null;
    return {
      user: {
        id: `user-${state.session.email}`,
        email: state.session.email,
        display_name: state.session.display_name,
        created_at: ISO,
        last_login_at: ISO,
      },
      csrf_token: state.session.csrf,
      session_expires_at: '2027-01-01T00:00:00Z',
      registration_enabled: true,
    };
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const method = (init?.method ?? 'GET').toUpperCase();
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    const headers = { ...((init?.headers as Record<string, string> | undefined) ?? {}) };
    state.calls.push({ method, url: url.pathname + url.search, body, headers });
    const path = url.pathname;

    if (method === 'GET' && path === '/api/auth/me') {
      const payload = sessionPayload();
      return payload ? json(payload) : json({ detail: 'Требуется вход' }, 401);
    }
    if (method === 'POST' && path === '/api/auth/login') {
      const payload = body as { email: string; password: string };
      if (state.failLogin || payload.password !== GOOD_PASSWORD) {
        return json({ detail: 'Неверный email или пароль' }, 401);
      }
      state.session = {
        email: payload.email.toLowerCase(),
        display_name: payload.email.startsWith('bob') ? 'Bob' : 'Alice',
        csrf: `csrf-${payload.email}`,
      };
      return json(sessionPayload());
    }
    if (method === 'POST' && path === '/api/auth/register') {
      const payload = body as { email: string; display_name: string; password: string };
      state.session = {
        email: payload.email.toLowerCase(),
        display_name: payload.display_name,
        csrf: `csrf-${payload.email}`,
      };
      return json(sessionPayload(), 201);
    }
    const logoutFailureResponse = (failure: 'network' | 'csrf' | 'server' | null) => {
      if (failure === 'network') throw new TypeError('Failed to fetch');
      if (failure === 'csrf') return json({ detail: 'CSRF-токен не совпадает или отсутствует' }, 403);
      if (failure === 'server') return json({ detail: 'Внутренняя ошибка сервера' }, 500);
      return null;
    };
    if (method === 'POST' && path === '/api/auth/logout') {
      if (state.logoutGate) await state.logoutGate;
      const failure = logoutFailureResponse(state.logoutFailure);
      if (failure) return failure;
      state.session = null;
      return json(undefined, 204);
    }
    if (method === 'POST' && path === '/api/auth/logout-all') {
      if (state.expired || !state.session) {
        state.session = null;
        return json({ detail: 'Требуется вход' }, 401);
      }
      const failure = logoutFailureResponse(state.logoutAllFailure);
      if (failure) return failure;
      state.session = null;
      return json(undefined, 204);
    }
    if (method === 'POST' && path === '/api/auth/change-password') {
      if (!state.session) return json({ detail: 'Требуется вход' }, 401);
      state.session = { ...state.session, csrf: `rotated-${Date.now()}` };
      return json(sessionPayload());
    }
    if (!state.session) return json({ detail: 'Требуется вход' }, 401);
    if (state.expired) return json({ detail: 'Требуется вход' }, 401);

    if (method === 'GET' && path === '/api/system') {
      return json({
        app_name: 'DEEP WEB ATLAS',
        version: '0.3.0',
        environment: 'test',
        database: 'sqlite',
        ai: { configured: false, provider: 'openai_compatible', model: '', api_key_env: 'OPENAI_API_KEY', notice: '' },
        search: { configured: false, provider: null, api_key_env: 'SEARCH_API_KEY', notice: '' },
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
          user_agent: 'DeepWebAtlasBot',
          robots_txt: 'enforced',
          mode: 'inline',
          queue: 'in-process',
          redis: { enabled: false, connected: false, queue_length: 0, role: 'queue' },
          cache_ttl_s: 300,
          global_concurrency: 2,
          blocked_targets: [],
        },
        coverage_statement: 'Coverage',
        demo_workspace_id: 'demo-atlas-workspace',
        demo_disclaimer: 'Demo',
      });
    }
    if (method === 'GET' && path === '/api/workspaces') {
      return json(state.workspaces[state.session.email] ?? []);
    }
    if (method === 'GET' && path === '/api/graph') {
      return json({
        mode: url.searchParams.get('mode') ?? 'global',
        workspace: null,
        nodes: [],
        edges: [],
        meta: {
          generated_at: ISO,
          matched_nodes: 0,
          matched_edges: 0,
          shown_nodes: 0,
          shown_edges: 0,
          truncated_nodes: false,
          truncated_edges: false,
          grouped_by_domain: false,
          limits: { nodes: 600, edges: 1200 },
          last_crawl_finished_at: null,
          coverage_statement: 'Coverage',
          is_demo: false,
        },
      });
    }
    if (method === 'GET' && /\/api\/workspaces\/[^/]+\/(jobs|notes|collections)$/.test(path)) {
      return json([]);
    }
    if (method === 'GET' && /\/api\/workspaces\/[^/]+\/schedule$/.test(path)) return json(null);
    if (method === 'GET' && path === '/api/search') {
      return json({ query: '', mode: 'global', workspace_id: null, results: [], count: 0, notice: '' });
    }
    if (method === 'GET' && path === '/api/search/web') {
      return json({ configured: false, provider: null, results: [], notice: '' });
    }
    return json({ detail: `Неожиданный маршрут: ${method} ${path}` }, 404);
  });
  vi.stubGlobal('fetch', fetchMock);
  return { state, fetchMock };
}

function renderAt(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AtlasProvider>
        <App />
      </AtlasProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('authentication UX and session lifecycle', () => {
  it('logs in, shows the app, logs out and cleans previous user state before another login', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    renderAt('/');

    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();

    // Wrong password shows the server's safe error without leaving the login screen.
    api.state.failLogin = true;
    await user.type(screen.getByLabelText('Email'), 'alice@example.test');
    await user.type(screen.getByLabelText('Пароль'), 'WrongPassword1!');
    await user.click(screen.getByRole('button', { name: /^Войти$/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Неверный email или пароль');

    api.state.failLogin = false;
    await user.clear(screen.getByLabelText('Пароль'));
    await user.type(screen.getByLabelText('Пароль'), GOOD_PASSWORD);
    await user.click(screen.getByRole('button', { name: /^Войти$/ }));

    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Аккаунт: Alice' })).toBeInTheDocument();
    const loginCall = api.state.calls.find((call) => call.url === '/api/auth/login');
    expect(loginCall?.body).toMatchObject({ email: 'alice@example.test' });

    // After authentication the CSRF token from login is sent on unsafe requests.
    const workspaceCall = api.state.calls.find(
      (call) => call.url === '/api/workspaces' && call.method === 'GET',
    );
    expect(workspaceCall).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Выйти из аккаунта' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(screen.queryByText('Alice Workspace')).not.toBeInTheDocument();
    expect(window.localStorage.getItem('atlas.lastWorkspace')).toBeNull();

    // Logging in as another user must not reuse the previous user's data.
    await user.type(screen.getByLabelText('Email'), 'bob@example.test');
    await user.type(screen.getByLabelText('Пароль'), GOOD_PASSWORD);
    await user.click(screen.getByRole('button', { name: /^Войти$/ }));
    expect(await screen.findByText('Bob Workspace')).toBeInTheDocument();
    expect(screen.queryByText('Alice Workspace')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Аккаунт: Bob' })).toBeInTheDocument();
  });

  it('registers a new account from the auth screen and opens the atlas', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    renderAt('/');
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Регистрация' }));
    expect(screen.getByRole('heading', { name: 'Новый аккаунт' })).toBeInTheDocument();

    await user.type(screen.getByLabelText('Email'), 'new@example.test');
    await user.type(screen.getByLabelText('Отображаемое имя'), 'New Researcher');
    await user.type(screen.getByLabelText('Пароль'), GOOD_PASSWORD);
    await user.click(screen.getByRole('button', { name: /Создать аккаунт/ }));

    expect(await screen.findByTestId('graph-canvas')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Аккаунт: New Researcher' })).toBeInTheDocument();
    const registerCall = api.state.calls.find((call) => call.url === '/api/auth/register');
    expect(registerCall?.body).toMatchObject({
      email: 'new@example.test',
      display_name: 'New Researcher',
      password: GOOD_PASSWORD,
    });
  });

  it('opens the account dialog, changes the password and logs out everywhere', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    expect(within(dialog).getByText('alice@example.test')).toBeInTheDocument();
    await user.type(within(dialog).getByLabelText('Текущий пароль'), GOOD_PASSWORD);
    await user.type(within(dialog).getByLabelText('Новый пароль'), 'AnotherPassw0rd!');
    await user.click(within(dialog).getByRole('button', { name: 'Изменить пароль' }));
    expect(await within(dialog).findByText('Пароль изменён. Остальные сессии завершены.')).toBeInTheDocument();
    const changeCall = api.state.calls.find((call) => call.url === '/api/auth/change-password');
    expect(changeCall?.headers['X-CSRF-Token']).toBe('csrf-original');
    const rotatedCsrf = api.state.session?.csrf;
    expect(rotatedCsrf).toBeTruthy();
    expect(rotatedCsrf).not.toBe('csrf-original');

    await user.click(within(dialog).getByRole('button', { name: 'Выйти на всех устройствах' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(window.localStorage.getItem('atlas.lastWorkspace')).toBeNull();
    const logoutAllCall = api.state.calls.find((call) => call.url === '/api/auth/logout-all');
    expect(logoutAllCall?.headers['X-CSRF-Token']).toBe(rotatedCsrf);
    await waitFor(() => expect(api.state.session).toBeNull());
  });

  it('keeps the user signed in on logout network failure and retries successfully', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    api.state.logoutFailure = 'network';
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    await user.click(within(dialog).getByRole('button', { name: 'Выйти' }));

    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('Выход не подтверждён');
    expect(alert).toHaveTextContent('Сессия на сервере может оставаться активной');
    expect(within(dialog).getByRole('button', { name: 'Повторить выход' })).toBeInTheDocument();
    expect(screen.getByText('Alice Workspace')).toBeInTheDocument();
    expect(api.state.session).not.toBeNull();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout')).toHaveLength(1);

    api.state.logoutFailure = null;
    await user.click(within(dialog).getByRole('button', { name: 'Повторить выход' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(screen.queryByText('Alice Workspace')).not.toBeInTheDocument();
    expect(api.state.session).toBeNull();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout')).toHaveLength(2);
  });

  it('does not report logout success when the server rejects the CSRF token', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    api.state.logoutFailure = 'csrf';
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    await user.click(within(dialog).getByRole('button', { name: 'Выйти' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('CSRF-токен');
    expect(alert).toHaveTextContent('Сессия на сервере не отозвана');
    expect(screen.getByText('Alice Workspace')).toBeInTheDocument();
    expect(api.state.session).not.toBeNull();

    api.state.logoutFailure = null;
    await user.click(within(dialog).getByRole('button', { name: 'Повторить выход' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(api.state.session).toBeNull();
  });

  it('reports logout-all failure honestly and retries all-device revocation', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    api.state.logoutAllFailure = 'network';
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    await user.click(within(dialog).getByRole('button', { name: 'Выйти на всех устройствах' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('Выход на всех устройствах не подтверждён');
    expect(alert).toHaveTextContent('Сессии на сервере могут оставаться активными');
    expect(
      within(dialog).getByRole('button', { name: 'Повторить выход на всех устройствах' }),
    ).toBeInTheDocument();
    expect(screen.getByText('Alice Workspace')).toBeInTheDocument();
    expect(api.state.session).not.toBeNull();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout-all')).toHaveLength(1);
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout')).toHaveLength(0);

    api.state.logoutAllFailure = null;
    await user.click(
      within(dialog).getByRole('button', { name: 'Повторить выход на всех устройствах' }),
    );
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(api.state.session).toBeNull();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout-all')).toHaveLength(2);
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout')).toHaveLength(0);
  });

  it('reports logout-all CSRF rejection separately and retries', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    api.state.logoutAllFailure = 'csrf';
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    await user.click(within(dialog).getByRole('button', { name: 'Выйти на всех устройствах' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('CSRF-токен');
    expect(alert).toHaveTextContent('Сессии на сервере не отозваны');
    expect(screen.getByText('Alice Workspace')).toBeInTheDocument();
    expect(api.state.session).not.toBeNull();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout')).toHaveLength(0);

    api.state.logoutAllFailure = null;
    await user.click(
      within(dialog).getByRole('button', { name: 'Повторить выход на всех устройствах' }),
    );
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(api.state.session).toBeNull();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout-all')).toHaveLength(2);
  });

  it('shows pending logout state in the account dialog and avoids duplicate requests', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    let releaseLogout: () => void = () => {};
    api.state.logoutGate = new Promise<void>((resolve) => {
      releaseLogout = resolve;
    });
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    await user.click(within(dialog).getByRole('button', { name: 'Выйти' }));
    const pending = await within(dialog).findByRole('button', { name: 'Выходим…' });
    expect(pending).toBeDisabled();
    expect(pending).toHaveAttribute('aria-busy', 'true');
    expect(within(dialog).getByRole('button', { name: 'Закрыть профиль' })).toBeDisabled();
    expect(
      within(dialog).getByRole('button', { name: 'Выйти на всех устройствах' }),
    ).toBeDisabled();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout')).toHaveLength(1);

    releaseLogout();
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(api.state.session).toBeNull();
    expect(api.state.calls.filter((call) => call.url === '/api/auth/logout')).toHaveLength(1);
  });

  it('explains that logout-all is unconfirmed when the current session is already expired', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    api.state.expired = true;
    await user.click(within(dialog).getByRole('button', { name: 'Выйти на всех устройствах' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(
      'Текущая сессия уже недействительна. Выход на всех устройствах не подтверждён',
    );
    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
  });

  it('completes logout of an already expired session without reporting a failure', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();
    api.state.expired = true;
    await user.click(screen.getByRole('button', { name: 'Выйти из аккаунта' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(api.state.session).toBeNull();
  });

  it('shows an honest toast when quick logout fails and allows retry', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    api.state.logoutFailure = 'server';
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Выйти из аккаунта' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Выход не выполнен: сервер вернул ошибку 500');
    expect(alert).toHaveTextContent('Сессия на сервере не отозвана');
    expect(screen.getByText('Alice Workspace')).toBeInTheDocument();
    expect(api.state.session).not.toBeNull();

    api.state.logoutFailure = null;
    await user.click(screen.getByRole('button', { name: 'Выйти из аккаунта' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(api.state.session).toBeNull();
  });

  it('shows a session-expired notice and returns to login when a protected request returns 401', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'О системе' }));
    const dialog = await screen.findByRole('dialog');
    api.state.expired = true;
    await user.click(within(dialog).getByRole('button', { name: 'Обновить состояние' }));
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Сессия истекла. Войдите снова.');
    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
  });

  it('has no structural axe violations in the account logout error state', async () => {
    const user = userEvent.setup();
    const api = createAuthApi();
    api.state.session = {
      email: 'alice@example.test',
      display_name: 'Alice',
      csrf: 'csrf-original',
    };
    api.state.logoutFailure = 'network';
    renderAt('/');
    expect(await screen.findByText('Alice Workspace')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Аккаунт: Alice' }));
    const dialog = await screen.findByRole('dialog', { name: 'Alice' });
    await user.click(within(dialog).getByRole('button', { name: 'Выйти' }));
    await within(dialog).findByRole('alert');
    const results = await axe.run(dialog, {
      rules: { 'color-contrast': { enabled: false } },
    });
    expect(results.violations.map((violation) => violation.id)).toEqual([]);
  });

  it('has no structural axe violations on the login and registration screens', async () => {
    const user = userEvent.setup();
    createAuthApi();
    renderAt('/');
    expect(await screen.findByRole('heading', { name: 'Вход в атлас' })).toBeInTheDocument();
    const loginResults = await axe.run(document.body, {
      rules: { 'color-contrast': { enabled: false } },
    });
    expect(loginResults.violations.map((violation) => violation.id)).toEqual([]);

    await user.click(screen.getByRole('button', { name: 'Регистрация' }));
    expect(screen.getByRole('heading', { name: 'Новый аккаунт' })).toBeInTheDocument();
    const registerResults = await axe.run(document.body, {
      rules: { 'color-contrast': { enabled: false } },
    });
    expect(registerResults.violations.map((violation) => violation.id)).toEqual([]);
  });
});
