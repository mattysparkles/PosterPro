import { afterEach, describe, expect, it, vi } from 'vitest';
import { jsonFetch } from '../lib/api';

describe('jsonFetch request cancellation', () => {
  afterEach(() => vi.restoreAllMocks());

  it('passes caller cancellation through and preserves AbortError', async () => {
    const caller = new AbortController();
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation((_url, options) => new Promise((_resolve, reject) => {
      options.signal.addEventListener('abort', () => {
        const error = new Error('aborted');
        error.name = 'AbortError';
        reject(error);
      }, { once: true });
    }));

    const request = jsonFetch('/api/listings?page=1', { signal: caller.signal });
    caller.abort();

    await expect(request).rejects.toMatchObject({ name: 'AbortError' });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true);
  });
});
