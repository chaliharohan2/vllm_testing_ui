import { spawn, type ChildProcess } from 'node:child_process'
import { existsSync } from 'node:fs'
import path from 'node:path'
import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'

const AGENT_SERVER_PORT = '8787'

let agentServer: ChildProcess | undefined

const agentServerPlugin = (): Plugin => ({
  name: 'agent-server',
  configureServer(server) {
    const python = path.resolve('.venv/bin/python')
    const script = path.resolve('agent_server/app.py')
    if (!existsSync(python) || !existsSync(script)) {
      server.config.logger.warn(
        'Agent server was not started. Install agent_server/requirements.txt into .venv first.',
      )
      return
    }
    if (agentServer && agentServer.exitCode === null && !agentServer.killed) return

    const env: NodeJS.ProcessEnv = { ...process.env, AGENT_SERVER_PORT }
    // Let Playwright use its default browser cache. A parent process sometimes
    // points this at a temporary directory that does not contain Chromium.
    delete env.PLAYWRIGHT_BROWSERS_PATH
    agentServer = spawn(python, [script], { stdio: 'inherit', env })
    const stop = () => {
      if (agentServer && !agentServer.killed) agentServer.kill()
      agentServer = undefined
    }
    server.httpServer?.once('close', stop)
  },
})

// The vLLM servers are listed in .env (VLLM_SERVERS) and only the agent server
// talks to them, so the dev server just forwards /api.
export default defineConfig({
  plugins: [react(), agentServerPlugin()],
  server: {
    proxy: {
      '/api': {
        target: `http://127.0.0.1:${AGENT_SERVER_PORT}`,
        changeOrigin: true,
        timeout: 0,
        proxyTimeout: 0,
      },
    },
  },
})
