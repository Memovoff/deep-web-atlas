import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  api,
  setCsrfToken,
  setUnauthorizedHandler,
} from './client';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('edge API workspace context', () => {
  afterEach(() => {
    setCsrfToken(null);
    setUnauthorizedHandler(null);
    vi.unstubAllGlobals();
  });

  it('sends workspace_id for edge detail, history and PATCH', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ edge: { id: 'e/1' } }))
      .mockResolvedValueOnce(jsonResponse({ edge_id: 'e1', workspace_id: 'ws-2', events: [] }))
      .mockResolvedValueOnce(jsonResponse({ id: 'e1', verification_status: 'confirmed' }));
    vi.stubGlobal('fetch', fetchMock);

    await api.edgeDetail('e/1', 'ws-1');
    await api.edgeReviewHistory('e1', 'ws-2');
    await api.updateEdge('e1', 'ws-3', { verification_status: 'confirmed', note: 'ok' });

    expect(fetchMock.mock.calls[0][0]).toBe('/api/edges/e%2F1?workspace_id=ws-1');
    expect(fetchMock.mock.calls[0][1]?.method).toBeUndefined();
    expect(fetchMock.mock.calls[1][0]).toBe('/api/edges/e1/review-history?workspace_id=ws-2');
    expect(fetchMock.mock.calls[2][0]).toBe('/api/edges/e1?workspace_id=ws-3');
    expect(fetchMock.mock.calls[2][1]).toMatchObject({
      method: 'PATCH',
      body: JSON.stringify({ verification_status: 'confirmed', note: 'ok' }),
    });
  });

  it('surfaces 404 and 422 details as ApiError with status', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: 'Связь не найдена' }, 404))
      .mockResolvedValueOnce(jsonResponse({ detail: 'Для связи нужен workspace_id' }, 422));
    vi.stubGlobal('fetch', fetchMock);

    await expect(api.edgeDetail('missing', 'ws-1')).rejects.toMatchObject({
      name: 'ApiError',
      status: 404,
      message: 'Связь не найдена',
    });
    const validationError = await api.edgeReviewHistory('e1', 'ws-1').catch((error) => error);
    expect(validationError).toBeInstanceOf(ApiError);
    expect(validationError).toMatchObject({
      status: 422,
      message: 'Для связи нужен workspace_id',
    });
  });
});

describe('authentication API client', () => {
  afterEach(() => {
    setCsrfToken(null);
    setUnauthorizedHandler(null);
    vi.unstubAllGlobals();
  });

  it('sends cookies, adds X-CSRF-Token on mutations and keeps GET free of it', async () => {
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        jsonResponse({ user: { id: 'u1' }, csrf_token: 'token-2' }),
    );
    vi.stubGlobal('fetch', fetchMock);
    setCsrfToken('token-1');

    await api.workspaces();
    await api.login({ email: 'a@example.test', password: 'password123' });
    await api.createWorkspace({ title: 'Secure' });
    await api.logout();

    const getInit = fetchMock.mock.calls[0][1] as RequestInit;
    expect(getInit.credentials).toBe('include');
    expect((getInit.headers as Record<string, string>)['X-CSRF-Token']).toBeUndefined();
    const loginInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect((loginInit.headers as Record<string, string>)['X-CSRF-Token']).toBe('token-1');
    const createInit = fetchMock.mock.calls[2][1] as RequestInit;
    expect(createInit.method).toBe('POST');
    expect((createInit.headers as Record<string, string>)['X-CSRF-Token']).toBe('token-1');
    const logoutInit = fetchMock.mock.calls[3][1] as RequestInit;
    expect(logoutInit.method).toBe('POST');
  });

  it('calls the unauthorized handler only for protected endpoints', async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: 'Неверный email или пароль' }, 401))
      .mockResolvedValueOnce(jsonResponse({ detail: 'Требуется вход' }, 401))
      .mockResolvedValueOnce(jsonResponse({ detail: 'Требуется вход' }, 401));
    vi.stubGlobal('fetch', fetchMock);

    await expect(api.login({ email: 'a@example.test', password: 'badpassword' })).rejects.toBeInstanceOf(
      ApiError,
    );
    expect(handler).not.toHaveBeenCalled();
    await expect(api.workspaces()).rejects.toMatchObject({ status: 401 });
    expect(handler).toHaveBeenCalledTimes(1);
    await expect(api.authMe()).rejects.toMatchObject({ status: 401 });
    expect(handler).toHaveBeenCalledTimes(1);
  });
});
