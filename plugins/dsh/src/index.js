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
  const session = agent.session
  const events = Array.isArray(session.events) ? session.events : []
  const start = state.initialized
    ? state.nextIndex
    : Math.max(0, events.length - config.captureLookback)
  const root = rootForSession(config, session)
  await ensureStore(config, root)
  let captured = 0
  for (let index = start; index < events.length; index += 1) {
    const mapped = transcriptEvent(events[index], index, session.id)
    if (!mapped?.content?.trim()) continue
    await logHostEvent(config, root, session.id, mapped.content, mapped)
    captured += 1
  }
  state.nextIndex = events.length
  state.initialized = true
  return captured
}

function dreamArguments(config, sessionId, options = {}) {
  const args = [
    'dream', '--provider', config.dreamProvider, '--session', sessionId,
    '--passes', String(config.dreamPasses), '--min-salience', String(config.minSalience),
    '--timeout', String(Math.max(1, Math.ceil(config.timeoutMs / 1000))), '--json',
  ]
  if (options.review) args.push('--review')
  if (options.instructions?.trim()) args.push('--instructions', options.instructions)
  if (config.dreamModel) args.push('--model', config.dreamModel)
  if (config.dreamUrl) args.push('--url', config.dreamUrl)
  if (config.dreamCommand) args.push('--command', config.dreamCommand)
  return args
}

async function runIdleTasks(config, agent, state, warn) {
  if (state.inFlight) return
  state.inFlight = true
  try {
    if (config.captureTranscripts) {
      try {
        await captureAgent(config, agent, state)
      } catch (error) {
        warn('DreamMem transcript capture failed', error)
        return
      }
    }
    const eventCount = Array.isArray(agent.session.events) ? agent.session.events.length : 0
    if (!config.autoDream || eventCount === 0 || state.lastDreamIndex === eventCount) return
    try {
      const root = rootForSession(config, agent.session)
      await ensureStore(config, root)
      const job = await runJson(config, root, dreamArguments(config, agent.session.id, { review: config.dreamReview }))
      if (config.dreamReview || job.status === 'applied' || job.status === 'unchanged') {
        state.lastDreamIndex = eventCount
      }
    } catch (error) {
      warn('DreamMem automatic dreaming failed', error)
    }
  } finally {
    state.inFlight = false
  }
}

function registerRecallTool(ctx, config) {
  ctx.tools.register(defineTool({
    name: 'dreammem_recall',
    description: 'Search durable cross-session memories and return compact candidates, not full evidence. Use narrow terms such as a function name, error, decision, or preference. Then call dreammem_read for relevant pages and dreammem_evidence for original context; rewrite the query or follow links if needed.',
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
          : 'No matching memories. Try a narrower entity, error, topic, or time reference.',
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
        'recall', args.query, '--limit', String(limit), '--json',
      ], exec.signal)
      return {
        results: results.map(result => ({
          path: result.path, kind: result.kind, topic: result.topic, status: result.status,
          summary: result.summary, content: result.summary, score: result.score,
        })),
      }
    },
    presentCall: args => ({ card: 'generic', title: 'Recall DreamMem', kind: 'search', rawInput: { query: args.query } }),
  }))
}

function registerReadTool(ctx, config) {
  ctx.tools.register(defineTool({
    name: 'dreammem_read',
    description: 'Read one complete DreamMem note or wiki page after recall or index navigation. Returns bounded content plus valid linked pages and evidence references. Follow links with another dreammem_read call when more context is needed.',
    parameters: {
      path: { type: 'string', required: true, description: 'A recalled or linked path: MEMORY.md, notes/<topic>/<id>.md, or wiki/<page>.md.' },
      maxChars: { type: 'integer', description: 'Content budget from 100 to 50000. Default 12000.' },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          path: { type: 'string', required: true }, kind: { type: 'string', required: true },
          topic: { type: 'string', required: true }, status: { type: 'string', required: true },
          content: { type: 'string', required: true }, truncated: { type: 'boolean', required: true },
          links: { type: 'array', required: true, items: { type: 'string' } },
          evidence: { type: 'array', required: true, items: { type: 'string' } },
        },
      },
      render: (_args, value) => [{
        type: 'text',
        text: [
          `${value.path} (${value.kind}/${value.status})`, '', value.content,
          value.truncated ? '\n[Content truncated; increase maxChars if needed.]' : '',
          value.links.length ? `\nLinked pages (call dreammem_read):\n${value.links.map(path => `- ${path}`).join('\n')}` : '',
          value.evidence.length ? `\nEvidence (call dreammem_evidence):\n${value.evidence.map(reference => `- ${reference}`).join('\n')}` : '',
        ].filter(Boolean).join('\n'),
      }],
    },
    async execute(args, exec) {
      if (!args.path?.trim()) throw new Error('path cannot be empty')
      const maxChars = args.maxChars ?? 12000
      if (!Number.isInteger(maxChars) || maxChars < 100 || maxChars > 50000) {
        throw new Error('maxChars must be between 100 and 50000')
      }
      const session = sessionFor(exec)
      const root = rootForSession(config, session)
      await ensureStore(config, root, exec.signal)
      return runJson(config, root, [
        'read', args.path, '--max-chars', String(maxChars), '--json',
      ], exec.signal)
    },
    presentCall: args => ({ card: 'generic', title: 'Read DreamMem page', kind: 'read', rawInput: { path: args.path } }),
  }))
}

function registerEvidenceTool(ctx, config) {
  ctx.tools.register(defineTool({
    name: 'dreammem_evidence',
    description: 'Read a bounded original-transcript window around an evidence event. Accepts session-id:event-id from a note or transcripts/session.jsonl#event-id from recall. Use it to verify context instead of trusting a summary alone.',
    parameters: {
      reference: { type: 'string', required: true, description: 'session-id:event-id or a recalled transcript path with #event-id.' },
      before: { type: 'integer', description: 'Preceding events, 0-20. Default 2.' },
      after: { type: 'integer', description: 'Following events, 0-20. Default 2.' },
      maxChars: { type: 'integer', description: 'Total event-text budget from 100 to 50000. Default 12000.' },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          session_id: { type: 'string', required: true }, event_id: { type: 'string', required: true },
          truncated: { type: 'boolean', required: true },
          events: {
            type: 'array', required: true,
            items: {
              type: 'object', additionalProperties: false,
              properties: {
                reference: { type: 'string', required: true }, id: { type: 'string', required: true },
                role: { type: 'string', required: true }, content: { type: 'string', required: true },
                created_at: { type: 'string', required: true }, tool_name: { type: 'string', required: true },
                is_target: { type: 'boolean', required: true }, truncated: { type: 'boolean', required: true },
              },
            },
          },
        },
      },
      render: (_args, value) => [{
        type: 'text',
        text: value.events.map(event =>
          `${event.is_target ? '[target]' : '[context]'} ${event.reference} (${event.role})\n${event.content}${event.truncated ? '\n[truncated]' : ''}`,
        ).join('\n\n'),
      }],
    },
    async execute(args, exec) {
      if (!args.reference?.trim()) throw new Error('reference cannot be empty')
      const before = args.before ?? 2
      const after = args.after ?? 2
      const maxChars = args.maxChars ?? 12000
      if (!Number.isInteger(before) || before < 0 || before > 20 || !Number.isInteger(after) || after < 0 || after > 20) {
        throw new Error('before and after must be between 0 and 20')
      }
      if (!Number.isInteger(maxChars) || maxChars < 100 || maxChars > 50000) {
        throw new Error('maxChars must be between 100 and 50000')
      }
      const session = sessionFor(exec)
      const root = rootForSession(config, session)
      await ensureStore(config, root, exec.signal)
      return runJson(config, root, [
        'evidence', args.reference, '--before', String(before), '--after', String(after),
        '--max-chars', String(maxChars), '--json',
      ], exec.signal)
    },
    presentCall: args => ({ card: 'generic', title: 'Read DreamMem evidence', kind: 'read', rawInput: { reference: args.reference } }),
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
      salience: { type: 'number', description: 'Future usefulness and startup-index priority, from 0 to 1.' },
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
      if (args.salience !== undefined && (!Number.isFinite(args.salience) || args.salience < 0 || args.salience > 1)) {
        throw new Error('salience must be between 0 and 1')
      }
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
    description: 'Consolidate durable memory from transcripts. Run applies validated changes with snapshots; propose leaves a candidate for human review. This tool cannot roll back versions.',
    parameters: {
      action: { type: 'string', required: true, enum: ['run', 'propose', 'diff', 'discard'] },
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
          : `${value.action}: ${value.jobId} (${value.status}).${value.status === 'proposed' ? ' Review with dreammem diff, then apply with the human-operated CLI.' : ''}`,
      }],
    },
    async execute(args, exec) {
      const session = sessionFor(exec)
      const root = rootForSession(config, session)
      await ensureStore(config, root, exec.signal)
      if (args.action === 'run' || args.action === 'propose') {
        const commandArgs = dreamArguments(config, session.id, {
          instructions: args.instructions,
          review: args.action === 'propose' || config.dreamReview,
        })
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

  if (config.captureTranscripts || config.autoDream) {
    ctx.on('agent/status', ({ agent, status }) => {
      if (status !== 'idle') return
      let state = captureStates.get(agent)
      if (!state) {
        state = { initialized: false, nextIndex: 0, inFlight: false, lastDreamIndex: -1 }
        captureStates.set(agent, state)
      }
      return runIdleTasks(config, agent, state, warn)
        .catch(error => warn('DreamMem idle task failed', error))
    })
  }

  registerRecallTool(ctx, config)
  registerReadTool(ctx, config)
  registerEvidenceTool(ctx, config)
  registerRememberTool(ctx, config)
  registerDreamTool(ctx, config)
}
