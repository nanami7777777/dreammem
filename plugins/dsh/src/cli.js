import { spawn } from 'node:child_process'
import { access, readFile } from 'node:fs/promises'
import { join } from 'node:path'

const MAX_OUTPUT_BYTES = 8 * 1024 * 1024

export class DreamMemCliError extends Error {
  constructor(message, options = {}) {
    super(message, options)
    this.name = 'DreamMemCliError'
    this.code = options.code || 'DREAMMEM_CLI_ERROR'
  }
}

export async function runDreammem(config, root, args, options = {}) {
  const finalArgs = [...config.commandArgs, '--root', root, ...args]
  return new Promise((resolve, reject) => {
    let settled = false
    let stdout = ''
    let stderr = ''
    const child = spawn(config.command, finalArgs, {
      shell: false,
      env: { ...process.env, PYTHONUNBUFFERED: '1' },
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    const cleanup = () => {
      clearTimeout(timer)
      options.signal?.removeEventListener('abort', onAbort)
    }
    const fail = error => {
      if (settled) return
      settled = true
      cleanup()
      reject(error)
    }
    const onAbort = () => {
      child.kill('SIGTERM')
      fail(new DreamMemCliError('DreamMem command aborted', { code: 'ABORTED', cause: options.signal?.reason }))
    }
    const timer = setTimeout(() => {
      child.kill('SIGTERM')
      fail(new DreamMemCliError(`DreamMem command timed out after ${config.timeoutMs} ms`, { code: 'TIMEOUT' }))
    }, config.timeoutMs)
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', chunk => {
      stdout += chunk
      if (stdout.length + stderr.length > MAX_OUTPUT_BYTES) {
        child.kill('SIGTERM')
        fail(new DreamMemCliError('DreamMem command output exceeded 8 MiB', { code: 'OUTPUT_LIMIT' }))
      }
    })
    child.stderr.on('data', chunk => {
      stderr += chunk
      if (stdout.length + stderr.length > MAX_OUTPUT_BYTES) {
        child.kill('SIGTERM')
        fail(new DreamMemCliError('DreamMem command output exceeded 8 MiB', { code: 'OUTPUT_LIMIT' }))
      }
    })
    child.on('error', error => {
      const message = error.code === 'ENOENT'
        ? `Cannot find ${config.command}. Install DreamMem with: python3 -m pip install -e <dreammem-checkout>`
        : error.message
      fail(new DreamMemCliError(message, { code: error.code || 'SPAWN_ERROR', cause: error }))
    })
    child.on('close', (code, signal) => {
      if (settled) return
      settled = true
      cleanup()
      if (code === 0) {
        resolve({ stdout, stderr })
      } else {
        reject(new DreamMemCliError(
          `DreamMem exited with code ${code ?? signal}: ${stderr.trim() || stdout.trim()}`,
          { code: 'EXIT_ERROR' },
        ))
      }
    })
    options.signal?.addEventListener('abort', onAbort, { once: true })
    if (options.signal?.aborted) onAbort()
  })
}

export async function ensureStore(config, root, signal) {
  try {
    await access(join(root, 'config.json'))
    return
  } catch {
    if (!config.autoInit) throw new DreamMemCliError(`DreamMem is not initialized at ${root}`, { code: 'NOT_INITIALIZED' })
  }
  try {
    await runDreammem(config, root, ['init'], { signal })
  } catch (error) {
    // A concurrent hook may have initialized the store after our first check.
    try {
      await access(join(root, 'config.json'))
      return
    } catch {
      throw error
    }
  }
}

export async function readMemoryIndex(root) {
  try {
    return await readFile(join(root, 'memory', 'MEMORY.md'), 'utf8')
  } catch (error) {
    if (error.code === 'ENOENT') return ''
    throw error
  }
}

export async function runJson(config, root, args, signal) {
  const { stdout } = await runDreammem(config, root, args, { signal })
  try {
    return JSON.parse(stdout)
  } catch (error) {
    throw new DreamMemCliError(`DreamMem returned invalid JSON: ${error.message}`, { code: 'INVALID_JSON', cause: error })
  }
}

export async function logHostEvent(config, root, session, content, options = {}) {
  if (!content?.trim()) return undefined
  const args = [
    'log', content, '--session', session, '--role', options.role || 'user',
    '--external-id', options.externalId || '',
  ]
  if (options.toolName) args.push('--tool-name', options.toolName)
  return runJson(config, root, args, options.signal)
}

export async function rememberFromTool(config, root, session, callId, args, signal) {
  const event = await logHostEvent(config, root, session, args.content, {
    role: 'assistant',
    toolName: 'dreammem_remember',
    externalId: `dsh-tool:${callId}`,
    signal,
  })
  const commandArgs = [
    'remember', args.content,
    '--kind', args.kind || 'fact',
    '--topic', args.topic || 'general',
    '--status', args.status || 'unverified',
    '--salience', String(args.salience ?? 1.0),
    '--session', event.session_id,
    '--evidence', `${event.session_id}:${event.id}`,
    '--json',
  ]
  for (const tag of args.tags || []) commandArgs.push('--tag', tag)
  return runJson(config, root, commandArgs, signal)
}
