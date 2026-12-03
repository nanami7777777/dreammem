import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import test from 'node:test'
import { DEFAULT_CONFIG, memoryRoot, normalizeConfig } from '../src/config.js'

test('default config is safe and project scoped', () => {
  const config = normalizeConfig()
  assert.equal(config.command, 'dreammem')
  assert.equal(config.autoInit, true)
  assert.equal(config.dreamProvider, 'heuristic')
  assert.equal(config.autoRecall, false)
  assert.equal(config.autoDream, true)
  assert.equal(config.dreamReview, false)
  assert.equal(config.dreamPasses, 1)
  assert.equal(config.minSalience, 0.4)
  assert.equal(memoryRoot(config, '/tmp/project'), resolve('/tmp/project/.dreammem'))
  assert.deepEqual(DEFAULT_CONFIG.commandArgs, [])
})

test('shared root and command arguments are supported', () => {
  const config = normalizeConfig({
    root: '/tmp/shared-memory', command: 'python3', commandArgs: ['-m', 'dreammem'],
  })
  assert.equal(memoryRoot(config, '/tmp/project'), '/tmp/shared-memory')
  assert.deepEqual(config.commandArgs, ['-m', 'dreammem'])
})

test('invalid provider, limits, and command arguments fail early', () => {
  assert.throws(() => normalizeConfig({ dreamProvider: 'remote' }), /dreamProvider/)
  assert.throws(() => normalizeConfig({ recallLimit: 0 }), /recallLimit/)
  assert.throws(() => normalizeConfig({ commandArgs: ['-m', 3] }), /commandArgs/)
  assert.throws(() => normalizeConfig({ command: '' }), /command/)
  assert.throws(() => normalizeConfig({ autoDream: 'yes' }), /autoDream/)
  assert.throws(() => normalizeConfig({ dreamPasses: 0 }), /dreamPasses/)
  assert.throws(() => normalizeConfig({ minSalience: 1.1 }), /minSalience/)
})
