import type { RunFrames } from './frames'

/** Gives the user a file to save. */
export function saveFile(name: string, content: Blob): void {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(content)
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

const cell = (text: string) => (/[",\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text)
/** Channels of a circuit say what they are; those of a motion run are in SI units. */
const heading = (channel: string) => channel + (channel.startsWith('V(') ? ' in V' : channel.startsWith('I(') ? ' in A' : '')

/** A recording as a table that every spreadsheet can open: a row for each sample, a column for each signal. */
export function toCsv(run: RunFrames): string {
  const rows = [['Time in s', ...run.channels.map(heading)].map(cell).join(',')]
  for (let i = 0; i < run.count; i++) {
    const row = [String(Number((run.t0 + i * run.dt).toPrecision(10)))]
    for (let c = 0; c < run.width; c++) row.push(String(Number(run.data[i * run.width + c]!.toPrecision(7))))
    rows.push(row.join(','))
  }
  return `${rows.join('\n')}\n`
}
