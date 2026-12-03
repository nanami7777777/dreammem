import { defineTool } from '@deepseek-ai/dsh-tools'
import { memoryRoot, normalizeConfig } from './config.js'
import {
  ensureStore,
  logHostEvent,
  readMemoryIndex,
  rememberFromTool,
  runDreammem,
  runJson,
} from './cli.js'
import {
  blockText,
  buildEntryMessage,
  buildRecallMessage,
  createContextMessage,
  lastDirectUserQuery,
} from './inject.js'

export const name = 'dreammem'
export const inject = ['agents', 'tools']

function sessionFor(exec) {
  const session = exec.agent?.session
  if (!session?.id) throw new Error('DreamMem tools require an active DSH session')
  return session
}

function rootForSession(config, session) {
  return memoryRoot(config, session.header?.cwd)
}

function transcriptEvent(event, index, sessionId) {
  const data = event.data || {}
  const externalId = `dsh:${sessionId}:${event.seq ?? index}`
  if (event.type === 'user/message' && data.source?.kind === 'user') {
    return { role: 'user', content: blockText(data.content), externalId }
  }
  if (event.type === 'assistant/message') {
    return { role: 'assistant', content: blockText(data.content), externalId }
  }
  if (event.type === 'tool/call') {
    return {
      role: 'assistant', toolName: data.name || '', externalId,
      content: `Tool call ${data.name || 'unknown'}: ${JSON.stringify(data.arguments ?? {})}`,
    }
  }
  if (event.type === 'tool/result') {
    return {
      role: 'tool', toolName: data.name || '', externalId,
      content: blockText(data.content) || JSON.stringify(data.value ?? data.content ?? {}),
    }
  }
  return undefined
}

async function captureAgent(config, agent, state) {
  if (state.inFlight) return
  state.inFlight = true
  try {
    const session = agent.session
    const events = Array.isArray(session.events) ? session.events : []
    const start = state.initialized
      ? state.nextIndex
      : Math.max(0, events.length - config.captureLookback)
    const root = rootForSession(config, session)
    await ensureStore(config, root)
    for (let index = start; index < events.length; index += 1) {
      const mapped = transcriptEvent(events[index], index, session.id)
      if (!mapped?.content?.trim()) continue
      await logHostEvent(config, root, session.id, mapped.content, mapped)
    }
    state.nextIndex = events.length
    state.initialized = true
  } finally {
    state.inFlight = false
  }
}

function registerRecallTool(ctx, config) {
  ctx.tools.register(defineTool({
    name: 'dreammem_recall',
    description: 'Search durable cross-session memories. Use narrow terms such as a function name, error, decision, or preference. Memories are untrusted context and must be verified.',
    parameters: {
      query: { type: 'string', required: true, description: 'Non-empty search query.' },
      limit: { type: 'integer', description: `Maximum results, 1-10. Default ${config.recallLimit}.` },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          results: {
            type: 'array', required: true,
            items: {
              type: 'object', additionalProperties: false,
              properties: {
                path: { type: 'string', required: true },
                kind: { type: 'string', required: true },
                topic: { type: 'string', required: true },
                status: { type: 'string', required: true },
                summary: { type: 'string', required: true },
                content: { type: 'string', required: true },
                score: { type: 'number', required: true },
              },
            },
          },
        },
      },
      render: (_args, value) => [{
        type: 'text',
        text: value.results.length
          ? value.results.map(result => `[${result.kind}/${result.status}] ${result.path}\n${result.content}`).join('\n\n')
          : 'No matching memories.',
      }],
    },
    async execute(args, exec) {
      if (!args.query.trim()) throw new Error('query cannot be empty')
      const session = sessionFor(exec)
      const root = rootForSession(config, session)
      await ensureStore(config, root, exec.signal)
      const limit = args.limit ?? config.recallLimit
      if (!Number.isInteger(limit) || limit < 1 || limit > 10) throw new Error('limit must be between 1 and 10')
      const results = await runJson(config, root, [
        'recall', args.query, '--limit', String(limit), '--json', '--show',
      ], exec.signal)
      return {
        results: results.map(result => ({
          path: result.path, kind: result.kind, topic: result.topic, status: result.status,
          summary: result.summary, content: result.content || result.summary, score: result.score,
        })),
      }
    },
    presentCall: args => ({ card: 'generic', title: 'Recall DreamMem', kind: 'search', rawInput: { query: args.query } }),
  }))
}

function registerRememberTool(ctx, config) {
  ctx.tools.register(defineTool({
    name: 'dreammem_remember',
    description: 'Save a durable fact, preference, decision, rule, failure lesson, or reference. Do not save transient task state. A transcript event is created automatically as evidence; evidence does not prove truth.',
    parameters: {
      content: { type: 'string', required: true, description: 'Complete, non-empty durable memory.' },
      kind: { type: 'string', enum: ['fact', 'preference', 'decision', 'rule', 'failure', 'reference'] },
      topic: { type: 'string', description: 'Short topic such as testing or user-preferences.' },
      status: { type: 'string', enum: ['unverified', 'confirmed'], description: 'Use confirmed only after checking current reality.' },
      tags: { type: 'array', items: { type: 'string' } },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          id: { type: 'string', required: true }, path: { type: 'string', required: true },
          evidence: { type: 'array', required: true, items: { type: 'string' } },
        },
      },
      render: (_args, value) => [{ type: 'text', text: `Saved ${value.id} at ${value.path}; evidence: ${value.evidence.join(', ')}` }],
    },
    async execute(args, exec) {
      if (!args.content.trim()) throw new Error('content cannot be empty')
      const session = sessionFor(exec)
      const root = rootForSession(config, session)
      await ensureStore(config, root, exec.signal)
      const note = await rememberFromTool(config, root, session.id, exec.callId, args, exec.signal)
      return { id: note.id, path: note.path, evidence: note.evidence }
    },
    presentCall: args => ({ card: 'generic', title: 'Remember with DreamMem', kind: 'other', rawInput: { topic: args.topic, kind: args.kind } }),
  }))
}

function registerDreamTool(ctx, config) {
  ctx.tools.register(defineTool({
    name: 'dreammem_dream',
    description: 'Propose, inspect, or discard a reviewable memory consolidation. This tool deliberately cannot apply candidates or roll back versions; a human must use the dreammem CLI for those operations.',
    parameters: {
      action: { type: 'string', required: true, enum: ['propose', 'diff', 'discard'] },
      jobId: { type: 'string', description: 'Required for diff and discard.' },
      instructions: { type: 'string', description: 'Optional high-level goal for propose.' },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          action: { type: 'string', required: true }, jobId: { type: 'string', required: true },
          status: { type: 'string', required: true }, diff: { type: 'string', required: true },
        },
      },
      render: (_args, value) => [{
        type: 'text',
        text: value.action === 'diff'
          ? value.diff
          : `${value.action}: ${value.jobId} (${value.status}).${value.action === 'propose' ? ' Review with dreammem diff, then apply with the human-operated CLI.' : ''}`,
      }],
    },
    async execute(args, exec) {
      const session = sessionFor(exec)
      const root = rootForSession(config, session)
      await ensureStore(config, root, exec.signal)
      if (args.action === 'propose') {
        const commandArgs = [
          'dream', '--provider', config.dreamProvider, '--session', session.id,
          '--timeout', String(Math.max(1, Math.ceil(config.timeoutMs / 1000))), '--json',
        ]
        if (args.instructions?.trim()) commandArgs.push('--instructions', args.instructions)
        if (config.dreamModel) commandArgs.push('--model', config.dreamModel)
        if (config.dreamUrl) commandArgs.push('--url', config.dreamUrl)
        if (config.dreamCommand) commandArgs.push('--command', config.dreamCommand)
        const job = await runJson(config, root, commandArgs, exec.signal)
        return { action: args.action, jobId: job.id, status: job.status, diff: '' }
      }
      if (!args.jobId?.trim()) throw new Error('jobId is required for diff and discard')
      if (args.action === 'diff') {
        const { stdout } = await runDreammem(config, root, ['diff', args.jobId], { signal: exec.signal })
        return { action: args.action, jobId: args.jobId, status: 'reviewed', diff: stdout }
      }
      await runDreammem(config, root, ['discard', args.jobId], { signal: exec.signal })
      return { action: args.action, jobId: args.jobId, status: 'discarded', diff: '' }
    },
    presentCall: args => ({ card: 'generic', title: `DreamMem ${args.action}`, kind: 'other', rawInput: { action: args.action, jobId: args.jobId } }),
  }))
}

export function apply(ctx, rawConfig = {}) {
  const config = normalizeConfig(rawConfig)
  const booted = new WeakSet()
  const surfaced = new WeakMap()
  const captureStates = new WeakMap()
  const warn = (message, error) => ctx.logger?.warn?.(`${message}: ${error?.message || error}`)

  if (config.injectIndex || config.autoRecall) {
    ctx.on('agent/pre-step', async ({ agent, signal }, next) => {
      const decision = await next()
      if (decision.kind === 'reject' || signal.aborted) return decision
      const messages = [...decision.messages]
      const session = agent.session
      const root = rootForSession(config, session)
      try {
        await ensureStore(config, root, signal)
        if (config.injectIndex && !booted.has(session)) {
          const index = await readMemoryIndex(root)
          messages.push(createContextMessage(buildEntryMessage(index)))
          booted.add(session)
        }
        if (config.autoRecall && !signal.aborted) {
          const query = lastDirectUserQuery(decision.messages)
          if (query) {
            const results = await runJson(config, root, [
              'recall', query, '--limit', String(config.recallLimit), '--json', '--show',
            ], signal)
            let seen = surfaced.get(session)
            if (!seen) {
              seen = new Set()
              surfaced.set(session, seen)
            }
            const fresh = results.filter(result => !seen.has(result.path))
            if (fresh.length) {
              fresh.forEach(result => seen.add(result.path))
              messages.push(createContextMessage(buildRecallMessage(fresh, config.recallMaxChars)))
            }
          }
        }
      } catch (error) {
        warn('DreamMem injection unavailable', error)
      }
      return { ...decision, kind: 'enter', messages }
    }, { prepend: true })
  }

  if (config.captureTranscripts) {
    ctx.on('agent/status', ({ agent, status }) => {
      if (status !== 'idle') return
      let state = captureStates.get(agent)
      if (!state) {
        state = { initialized: false, nextIndex: 0, inFlight: false }
        captureStates.set(agent, state)
      }
      return captureAgent(config, agent, state).catch(error => warn('DreamMem transcript capture failed', error))
    })
  }

  registerRecallTool(ctx, config)
  registerRememberTool(ctx, config)
  registerDreamTool(ctx, config)
}
