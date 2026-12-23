import { expect, test } from 'vitest'
import { fieldText, limitText, plainNames, readField, type Dimension } from '@/lib/dimensions'

const width: Dimension = { name: 'wall_width', kind: 'length', value: { value: 12.5, unit: 'mm' }, minimum: 0, above_minimum: true, maximum: null, choices: null }
const teeth: Dimension = { name: 'teeth', kind: 'integer', value: 20, minimum: 12, above_minimum: false, maximum: 400, choices: null }
const angle: Dimension = { ...width, name: 'pressure_angle', kind: 'angle', value: { value: 20, unit: 'deg' }, minimum: 14.5, maximum: 30 }

test('a typed number gets the unit of the field, and another unit can be written', () => {
  expect(fieldText(width.value)).toBe('12.5')
  expect(readField(width, ' 14 ')).toEqual({ value: 14, unit: 'mm' })
  expect(readField(width, '14,5')).toEqual({ value: 14.5, unit: 'mm' })
  expect(readField(width, '1 in')).toEqual({ value: 1, unit: 'in' })
  expect(readField(width, 'wide')).toBeNull()
  expect(readField(width, '')).toBeNull()
  expect(readField(teeth, '24')).toBe(24)
  expect(readField(teeth, '24 mm')).toBeNull()
})

test('limits and names in words', () => {
  expect(limitText(width)).toBe('more than 0 mm')
  expect(limitText(teeth)).toBe('12 to 400')
  expect(limitText(angle)).toBe('14.5 to 30°')
  expect(plainNames('wall_width must be more than 0 mm', [width])).toBe('Wall width must be more than 0 mm')
})
