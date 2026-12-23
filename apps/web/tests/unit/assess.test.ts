import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test } from 'vitest'
import { assessRequest } from '@/lib/assess'

test('the button and the MCP prompt ask for the same', () => {
  const source = readFileSync(resolve(import.meta.dirname, '../../../../packages/tools/forge_tools/assess.py'), 'utf8')
  const block = /ASSESS_REQUEST = \(([\s\S]*?)\n\)/.exec(source)![1]!
  const template = [...block.matchAll(/"((?:[^"\\]|\\.)*)"/g)].map((m) => m[1]).join('')
  expect(assessRequest()).toBe(template.replace('{where}', ''))
  expect(assessRequest('lamp')).toBe(template.replace('{where}', ' in the Forge project `lamp`'))
})
