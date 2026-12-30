import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api } from './client';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('edge API workspace context', () => {
  afterEach(() => {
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
