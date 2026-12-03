import assert from 'node:assert/strict'
import test from 'node:test'
import { buildRecallMessage, createContextMessage, lastDirectUserQuery } from '../src/inject.js'

test('only direct user messages drive automatic recall', () => {
  const messages = [
    { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: 'first' }] },
    { role: 'user', source: { kind: 'dreammem' }, content: [{ type: 'text', text: 'injected' }] },
    { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: 'current pytest question' }] },
  ]
  assert.equal(lastDirectUserQuery(messages), 'current pytest question')
  assert.equal(lastDirectUserQuery([messages[1]]), '')
})

test('context messages use the current custom source kind', () => {
  const message = createContextMessage('memory')
  assert.equal(message.role, 'user')
  assert.deepEqual(message.source, { kind: 'dreammem', form: 'recall' })
  assert.ok(message.id)
  assert.ok(Object.isFrozen(message))
})

test('recall injection is bounded and marked untrusted', () => {
  const text = buildRecallMessage([
    { path: 'notes/a.md', kind: 'rule', status: 'confirmed', content: 'x'.repeat(5000) },
    { path: 'notes/b.md', kind: 'fact', status: 'unverified', content: 'must not appear' },
  ], 800)
  assert.ok(text.length <= 1000)
  assert.match(text, /untrusted/)
  assert.doesNotMatch(text, /must not appear/)
})
