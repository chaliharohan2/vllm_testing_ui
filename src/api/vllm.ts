import type { ModelsResponse } from '../types'

const errorMessage = async (response: Response): Promise<string> => {
  try {
    const body = (await response.json()) as {
      error?: string | { message?: string }
      message?: string
    }
    const error = typeof body.error === 'string' ? body.error : body.error?.message
    return error || body.message || response.statusText
  } catch {
    return response.statusText || `HTTP ${response.status}`
  }
}

/** Lists the models of one configured server through the agent server. */
export const fetchModels = async (
  apiKey: string,
  server: string,
  signal?: AbortSignal,
): Promise<string[]> => {
  const token = apiKey.trim()
  const response = await fetch(`/api/servers/${encodeURIComponent(server)}/models`, {
    // Servers started without `--api-key` reject requests that carry an
    // Authorization header, so the agent server only sends one when a key
    // was supplied here or in .env.
    headers: token ? { 'X-Api-Key': token } : {},
    signal,
  })

  if (!response.ok) {
    throw new Error(`Could not load models: ${await errorMessage(response)}`)
  }

  const payload = (await response.json()) as ModelsResponse
  return payload.data.map(({ id }) => id).filter(Boolean).sort()
}
