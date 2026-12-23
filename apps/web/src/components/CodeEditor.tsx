import { indentWithTab } from '@codemirror/commands'
import { cpp } from '@codemirror/lang-cpp'
import { HighlightStyle, indentUnit, syntaxHighlighting } from '@codemirror/language'
import { EditorState } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { tags as t } from '@lezer/highlight'
import { basicSetup } from 'codemirror'
import { useEffect, useImperativeHandle, useRef, type Ref } from 'react'

const colours = HighlightStyle.define([
  { tag: [t.keyword, t.controlKeyword, t.modifier, t.processingInstruction], color: 'var(--color-beam)' },
  { tag: [t.typeName, t.standard(t.typeName)], color: '#b9b4ff' },
  { tag: [t.function(t.variableName), t.function(t.definition(t.variableName))], color: '#f3d9a4' },
  { tag: [t.number, t.bool], color: '#ffb48a' },
  { tag: [t.string, t.character], color: '#a5dcb4' },
  { tag: t.comment, color: 'var(--color-dim)' },
])
const look = EditorView.theme({
  '&': { height: '100%', backgroundColor: 'var(--color-screen)', color: 'var(--color-ink)', fontSize: '13.5px' },
  '&.cm-focused': { outline: 'none' },
  '.cm-scroller': { fontFamily: 'var(--font-code)', fontVariantLigatures: 'none', lineHeight: '1.6' },
  '.cm-gutters': { backgroundColor: 'var(--color-screen)', color: 'var(--color-dim)', border: 'none' },
  '.cm-activeLine, .cm-activeLineGutter': { backgroundColor: '#8be4ff0d' },
  '.cm-cursor': { borderLeftColor: 'var(--color-beam)' },
  '&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground': { backgroundColor: '#8be4ff33' },
  '.cm-matchingBracket, &.cm-focused .cm-matchingBracket': { backgroundColor: '#8be4ff33' },
  '.cm-panels': { backgroundColor: 'var(--color-panel)', color: 'var(--color-ink)' },
  '.cm-tooltip': { backgroundColor: 'var(--color-panel)', border: '1px solid var(--color-edge2)' },
  '.cm-tooltip-autocomplete > ul > li[aria-selected]': { backgroundColor: 'var(--color-raised)', color: 'var(--color-ink)' },
}, { dark: true })

export interface EditorHandle { insert: (text: string) => void; goTo: (line: number, column: number) => void }

/** The text belongs to the editor. A new `text` replaces it in one step, so undo brings the old text back. */
export function CodeEditor({ text, label, onChange, ref }: { text: string; label: string; onChange: (text: string) => void; ref?: Ref<EditorHandle> }) {
  const box = useRef<HTMLDivElement>(null)
  const view = useRef<EditorView | null>(null)
  const change = useRef(onChange)
  const outside = useRef(false) // the text is being set from here, not typed
  useEffect(() => { change.current = onChange })
  useEffect(() => {
    const editor = new EditorView({
      parent: box.current!,
      state: EditorState.create({
        doc: text,
        extensions: [
          basicSetup, cpp(), indentUnit.of('  '), look, syntaxHighlighting(colours), EditorView.lineWrapping,
          keymap.of([indentWithTab]), // Escape, then Tab, leaves the editor
          EditorView.contentAttributes.of({ 'aria-label': label }),
          EditorView.updateListener.of((u) => { if (u.docChanged && !outside.current) change.current(u.state.doc.toString()) }),
        ],
      }),
    })
    view.current = editor
    return () => { view.current = null; editor.destroy() }
  }, [label]) // eslint-disable-line
  useEffect(() => {
    const editor = view.current
    if (!editor || editor.state.doc.toString() === text) return
    outside.current = true
    editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: text } })
    outside.current = false
  }, [text])
  useImperativeHandle(ref, () => ({
    insert: (s) => { const v = view.current; if (v) { v.dispatch(v.state.replaceSelection(s)); v.focus() } },
    goTo: (line, column) => {
      const v = view.current
      if (!v || line > v.state.doc.lines) return
      const at = v.state.doc.line(line)
      const spot = Math.min(at.from + Math.max(column - 1, 0), at.to)
      v.dispatch({ selection: { anchor: spot }, effects: EditorView.scrollIntoView(spot, { y: 'center' }) })
      v.focus()
    },
  }), [])
  return <div ref={box} className="h-full min-h-0 overflow-hidden" />
}
