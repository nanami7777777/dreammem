import { resolve } from 'node:path'

export const DEFAULT_CONFIG = Object.freeze({
  command: 'dreammem',
  commandArgs: [],
  root: '',
  autoInit: true,
  injectIndex: true,
  autoRecall: false,
  recallLimit: 3,
  recallMaxChars: 6000,
  timeoutMs: 20000,
  captureTranscripts: true,
  captureLookback: 50,
  autoDream: true,
  dreamReview: false,
  dreamPasses: 1,
  minSalience: 0.4,
  dreamProvider: 'heuristic',
  dreamModel: '',
  dreamUrl: 'http://127.0.0.1:11434',
  dreamCommand: '',
})

function integer(value, name, minimum, maximum) {
  if (!Number.isInteger(value) || value < minimum || value > maximum) {
    throw new Error(`${name} must be an integer between ${minimum} and ${maximum}`)
  }
  return value
}

export function normalizeConfig(input = {}) {
  if (input === null || typeof input !== 'object' || Array.isArray(input)) {
    throw new Error('DreamMem DSH config must be an object')
  }
  const config = { ...DEFAULT_CONFIG, ...input }
  for (const key of ['command', 'root', 'dreamModel', 'dreamUrl', 'dreamCommand']) {
    if (typeof config[key] !== 'string') throw new Error(`${key} must be a string`)
  }
  if (!config.command.trim()) throw new Error('command cannot be empty')
  if (!Array.isArray(config.commandArgs) || config.commandArgs.some(value => typeof value !== 'string')) {
    throw new Error('commandArgs must be an array of strings')
  }
  for (const key of ['autoInit', 'injectIndex', 'autoRecall', 'captureTranscripts', 'autoDream', 'dreamReview']) {
    if (typeof config[key] !== 'boolean') throw new Error(`${key} must be a boolean`)
  }
  config.recallLimit = integer(config.recallLimit, 'recallLimit', 1, 10)
  config.recallMaxChars = integer(config.recallMaxChars, 'recallMaxChars', 500, 50000)
  config.timeoutMs = integer(config.timeoutMs, 'timeoutMs', 100, 300000)
  config.captureLookback = integer(config.captureLookback, 'captureLookback', 1, 500)
  config.dreamPasses = integer(config.dreamPasses, 'dreamPasses', 1, 5)
  if (typeof config.minSalience !== 'number' || !Number.isFinite(config.minSalience) || config.minSalience < 0 || config.minSalience > 1) {
    throw new Error('minSalience must be a number between 0 and 1')
  }
  if (!['heuristic', 'ollama', 'command'].includes(config.dreamProvider)) {
    throw new Error('dreamProvider must be heuristic, ollama, or command')
  }
  return config
}

export function memoryRoot(config, cwd) {
  if (config.root.trim()) return resolve(config.root)
  if (process.env.DREAMMEM_HOME?.trim()) return resolve(process.env.DREAMMEM_HOME)
  return resolve(cwd || process.cwd(), '.dreammem')
}
