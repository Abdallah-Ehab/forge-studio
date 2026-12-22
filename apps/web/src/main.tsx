import '@fontsource/b612/latin-400.css'
import '@fontsource/b612/latin-700.css'
import '@fontsource/jetbrains-mono/latin-400.css'
import '@fontsource/barlow/latin-400.css'
import '@fontsource/barlow/latin-500.css'
import '@fontsource/barlow/latin-600.css'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { Catch, NeedsCurrentServer } from './components/Trouble'
import { Api } from './lib/api'
import { setTransport } from './state/studio'
import './styles.css'

const query = new URLSearchParams(location.search)

if (query.has('mock')) {
  const { MockServer } = await import('./mocks/server')
  const until = query.get('until')
  const server = new MockServer({
    speed: Number(query.get('speed') ?? 1) || 1,
    stress: query.has('stress'),
    until: until === 'G1' || until === 'G2' || until === 'G3' || until === 'G4' || until === 'end' ? until : undefined,
  })
  setTransport(new Api(server.fetch), server.socket)
  Object.assign(window, { forgeMock: server })
}

const app = <App mock={query.has('mock')} initialProject={query.get('project')} />
createRoot(document.getElementById('root')!).render(
  <StrictMode><Catch whole>{query.has('mock') ? app : <NeedsCurrentServer>{app}</NeedsCurrentServer>}</Catch></StrictMode>,
)
