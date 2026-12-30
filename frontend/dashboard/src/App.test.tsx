import { render, screen } from '@testing-library/react'
import { expect, test, vi } from 'vitest'
import App from './App.tsx'

test.each([
  [200, /are running/],
  [503, /database is not ready/],
  [500, /not reachable/],
])('shows backend status for HTTP %i', async (status, message) => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status })))
  render(<App />)
  expect(await screen.findByText(message)).toBeInTheDocument()
})

test('shows when the request itself fails', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('network')))
  render(<App />)
  expect(await screen.findByText(/not reachable/)).toBeInTheDocument()
})
