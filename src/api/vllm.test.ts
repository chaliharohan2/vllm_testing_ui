import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchModels } from './vllm'

describe('fetchModels', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('asks the agent server for the models of the chosen server', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ data: [{ id: 'model-a' }] }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchModels('  live-key ', 's1')).resolves.toEqual(['model-a'])
    expect(fetchMock).toHaveBeenCalledWith('/api/servers/s1/models', {
      headers: { 'X-Api-Key': 'live-key' },
      signal: undefined,
    })
  })

  it('sends no key header when none was typed and reports the server error', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 502,
      statusText: 'Bad Gateway',
      json: async () => ({ error: 'Could not reach Other (ConnectError).' }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchModels('', 's1')).rejects.toThrow(
      'Could not load models: Could not reach Other (ConnectError).',
    )
    expect(fetchMock.mock.calls[0][1].headers).toEqual({})
  })
})
