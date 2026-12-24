/** Numbers in what a board prints, for a graph. */
export interface Series { names: string[]; rows: number[][] }

const LINES = 300
const LEAST = 5
const NUMBER = /^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i
/** The number in a word such as `21.5`, `21.5C` or `45%`. */
const numberOf = (word: string) => {
  const found = /^([-+]?[\d.]+(?:e[-+]?\d+)?)\s*[°%\p{L}/]{0,6}$/iu.exec(word)
  return found && NUMBER.test(found[1]!) ? Number(found[1]) : null
}

/** `temp: 21.5, light: 300`, `21.5 300` or just `21.5`. Null for a line that isn't only that. */
function values(line: string): { name: string; value: number }[] | null {
  const named = [...line.matchAll(/([\p{L}_][\p{L}\d_ ]*?)\s*[:=]\s*([-+]?[\d.]+(?:e[-+]?\d+)?)[ °%\p{L}/]{0,7}?(?=[,;\t]|\s+[\p{L}_][\p{L}\d_]*\s*[:=]|\s*$)/giu)]
  if (named.length) return named.every((m) => NUMBER.test(m[2]!)) ? named.map((m) => ({ name: m[1]!.trim(), value: Number(m[2]) })) : null
  const words = line.trim().split(/\s*[,;\t]\s*|\s+/).filter(Boolean)
  const found = words.map(numberOf)
  return words.length && words.length <= 6 && found.every((v) => v !== null) ? found.map((value, n) => ({ name: words.length > 1 ? `Value ${n + 1}` : 'Value', value: value! })) : null
}

/** The last lines as numbers, if most of them are. The last line may still be on its way, so it doesn't count. */
export function seriesOf(text: string): Series | null {
  const lines = text.split('\n').slice(0, -1).filter((l) => l.trim()).slice(-LINES)
  const read = lines.map((l) => (l.length > 200 ? null : values(l)))
  const last = read.findLast((r) => r)
  if (!last) return null
  const names = last.map((v) => v.name)
  const same = read.filter((r) => r?.length === names.length && r.every((v, n) => v.name === names[n]))
  if (same.length < LEAST || same.length < read.length / 2 || new Set(names).size < names.length) return null
  return { names, rows: same.map((r) => r!.map((v) => v.value)) }
}
