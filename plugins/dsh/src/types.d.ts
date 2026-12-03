import type {} from '@deepseek-ai/dsh-llm'

declare module '@deepseek-ai/dsh-llm' {
  interface MessageSourceMap {
    dreammem: {
      kind: 'dreammem'
      form: 'recall'
    }
  }
}
