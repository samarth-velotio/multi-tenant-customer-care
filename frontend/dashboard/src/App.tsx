import { useEffect, useState } from 'react'

type Health = 'checking' | 'ok' | 'database_problem' | 'unreachable'

const messages: Record<Health, string> = {
  checking: 'Checking the backend…',
  ok: 'Backend and database are running.',
  database_problem: 'The backend is running, but the database is not ready. Run "make db".',
  unreachable: 'The backend is not reachable. Run "make backend".',
}

async function fetchHealth(signal: AbortSignal): Promise<Health> {
  const response = await fetch('/api/health', { signal })
  if (response.ok) return 'ok'
  return response.status === 503 ? 'database_problem' : 'unreachable'
}

export default function App() {
  const [health, setHealth] = useState<Health>('checking')

  useEffect(() => {
    const controller = new AbortController()
    fetchHealth(controller.signal)
      .catch((): Health => 'unreachable')
      .then((result) => {
        if (!controller.signal.aborted) setHealth(result)
      })
    return () => controller.abort()
  }, [])

  return (
    <main>
      <h1>Customer Care Dashboard</h1>
      <p role="status">{messages[health]}</p>
    </main>
  )
}
