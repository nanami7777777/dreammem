import assert from 'node:assert/strict'
import test from 'node:test'
import { runDreammem } from '../src/cli.js'

function nodeConfig(script, timeoutMs = 2000) {
  return { command: process.execPath, commandArgs: ['-e', script, '--'], timeoutMs }
}

test('CLI runner passes arguments literally without a shell', async () => {
  const config = nodeConfig('console.log(JSON.stringify(process.argv.slice(1)))')
  const { stdout } = await runDreammem(config, '/tmp/root with spaces', ['recall', 'x; echo unsafe'])
  const args = JSON.parse(stdout)
  assert.ok(args.includes('/tmp/root with spaces'))
  assert.ok(args.includes('x; echo unsafe'))
})

test('nonzero exits reject with stderr', async () => {
  const config = nodeConfig("console.error('expected failure'); process.exit(7)")
  await assert.rejects(runDreammem(config, '/tmp/root', []), /expected failure/)
})

test('timeouts terminate the child process', async () => {
  const config = nodeConfig('setTimeout(() => {}, 10000)', 100)
  await assert.rejects(runDreammem(config, '/tmp/root', []), error => error.code === 'TIMEOUT')
})

test('abort signals terminate the child process', async () => {
  const config = nodeConfig('setTimeout(() => {}, 10000)')
  const controller = new AbortController()
  const promise = runDreammem(config, '/tmp/root', [], { signal: controller.signal })
  controller.abort()
  await assert.rejects(promise, error => error.code === 'ABORTED')
})
