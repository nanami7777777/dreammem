import assert from 'node:assert/strict'
import { mkdtemp, readFile, readdir } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { apply, inject, name } from '../src/index.js'

function harness(config = {}) {
  const listeners = new Map()
  const tools = new Map()
  const warnings = []
  const ctx = {
    tools: { register: tool => tools.set(tool.name, tool) },
    on: (event, listener) => listeners.set(event, listener),
    logger: { warn: message => warnings.push(message) },
  }
  apply(ctx, config)
  return { listeners, tools, warnings }
}

function agentFor(root) {
  return {
    session: {
      id: 'dsh-session-one',
      header: { cwd: root },
      events: [],
    },
  }
}

test('plugin registers the three safe tools and current lifecycle hooks', () => {
  const { listeners, tools } = harness({ captureTranscripts: false, autoDream: false })
  assert.equal(name, 'dreammem')
  assert.deepEqual(inject, ['agents', 'tools'])
  assert.deepEqual([...tools.keys()].sort(), ['dreammem_dream', 'dreammem_recall', 'dreammem_remember'])
  assert.ok(listeners.has('agent/pre-step'))
  assert.equal(listeners.has('agent/status'), false)
  assert.equal(tools.has('dreammem_apply'), false)
  assert.equal(tools.has('dreammem_rollback'), false)
})

test('injection fails open when the DreamMem executable is unavailable', async () => {
  const root = await mkdtemp(join(tmpdir(), 'dreammem-dsh-missing-'))
  const { listeners, warnings } = harness({ command: '/definitely/missing/dreammem' })
  const agent = agentFor(root)
  const direct = { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: 'hello' }] }
  const decision = await listeners.get('agent/pre-step')(
    { agent, signal: new AbortController().signal },
    async () => ({ kind: 'enter', messages: [direct], startsRequestSeries: true }),
  )
  assert.equal(decision.kind, 'enter')
  assert.equal(decision.startsRequestSeries, true)
  assert.deepEqual(decision.messages, [direct])
  assert.equal(warnings.length, 1)
})

const integration = process.env.DREAMMEM_TEST_COMMAND ? test : test.skip

integration('real CLI: remember, inject, recall, dream, capture, and idempotent replay', async () => {
  const root = await mkdtemp(join(tmpdir(), 'dreammem-dsh-integration-'))
  const { listeners, tools, warnings } = harness({
    command: process.env.DREAMMEM_TEST_COMMAND,
    root: join(root, 'store'),
    timeoutMs: 10000,
  })
  const agent = agentFor(root)
  const signal = new AbortController().signal
  const exec = { agent, signal, callId: 'call-remember-1' }

  const remembered = await tools.get('dreammem_remember').execute({
    content: 'Use pytest for this project.', kind: 'rule', topic: 'testing', status: 'confirmed',
  }, exec)
  assert.match(remembered.evidence[0], /^dsh-session-one:evt_/)

  const recalled = await tools.get('dreammem_recall').execute({ query: 'pytest' }, exec)
  assert.ok(recalled.results.some(result => result.kind === 'rule' && result.status === 'confirmed'))
  assert.ok(recalled.results.some(result => result.kind === 'transcript' && result.status === 'raw'))

  const direct = { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: 'How do I run pytest?' }] }
  const first = await listeners.get('agent/pre-step')(
    { agent, signal }, async () => ({ kind: 'enter', messages: [direct], startsRequestSeries: true }),
  )
  assert.equal(first.startsRequestSeries, true)
  assert.equal(first.messages.length, 3)
  assert.ok(first.messages.slice(1).every(message => message.source.kind === 'dreammem'))
  assert.match(first.messages[1].content[0].text, /MEMORY.md/)
  assert.match(first.messages[2].content[0].text, /Use pytest/)

  const second = await listeners.get('agent/pre-step')(
    { agent, signal }, async () => ({ kind: 'enter', messages: [direct] }),
  )
  assert.equal(second.messages.length, 1)

  const proposed = await tools.get('dreammem_dream').execute({
    action: 'propose', instructions: 'Keep tested project rules.',
  }, exec)
  assert.equal(proposed.status, 'proposed')
  const diff = await tools.get('dreammem_dream').execute({ action: 'diff', jobId: proposed.jobId }, exec)
  assert.match(diff.diff, /wiki\/testing.md/)
  const discarded = await tools.get('dreammem_dream').execute({ action: 'discard', jobId: proposed.jobId }, exec)
  assert.equal(discarded.status, 'discarded')
  const applied = await tools.get('dreammem_dream').execute({ action: 'run' }, exec)
  assert.equal(applied.status, 'applied')
  const appliedDiff = await tools.get('dreammem_dream').execute({ action: 'diff', jobId: applied.jobId }, exec)
  assert.match(appliedDiff.diff, /wiki\/testing.md/)

  agent.session.events = [
    { type: 'user/message', data: { source: { kind: 'user' }, content: [{ type: 'text', text: '/remember capture this' }] } },
    { type: 'assistant/message', data: { content: [{ type: 'text', text: 'captured answer' }] } },
    { type: 'tool/result', data: { name: 'bash', content: [{ type: 'text', text: 'tool output' }] } },
  ]
  await listeners.get('agent/status')({ agent, status: 'idle' })
  const staging = join(root, 'store', 'staging')
  const jobsAfterFirstIdle = await readdir(staging)
  await listeners.get('agent/status')({ agent, status: 'idle' })
  assert.equal((await readdir(staging)).length, jobsAfterFirstIdle.length)
  const transcript = await readFile(join(root, 'store', 'transcripts', 'dsh-session-one.jsonl'), 'utf8')
  assert.equal(transcript.trim().split('\n').length, 4) // one evidence event + three captured events
  const autoRecalled = await tools.get('dreammem_recall').execute({ query: 'capture this' }, exec)
  assert.ok(autoRecalled.results.some(result => result.kind === 'fact' && result.status === 'unverified'))
  assert.deepEqual(warnings, [])
})
