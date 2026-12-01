import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { User } from '../api/types'
import HomePage from './HomePage'

const auth = { user: null as User | null, loading: false }
vi.mock('../auth/AuthContext', () => ({ useAuth: () => auth }))
vi.mock('./TripsPage', () => ({ default: () => <div>Trips list</div> }))

beforeEach(() => {
  auth.user = null
  auth.loading = false
})

function renderHome() {
  return render(
    <MemoryRouter initialEntries={['/']}>
      <Routes>
        <Route path="/" element={<HomePage />} />
        <Route path="/register" element={<div>Register page</div>} />
        <Route path="/login" element={<div>Login page</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('HomePage', () => {
  it('shows the landing page to signed-out visitors', () => {
    renderHome()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/group trips/i)
    expect(screen.getByRole('heading', { name: 'How it works' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Ready to get started?' })).toBeInTheDocument()
    expect(screen.queryByText('Trips list')).not.toBeInTheDocument()
  })

  it('sends "Get started" to registration', async () => {
    const user = userEvent.setup()
    renderHome()
    await user.click(screen.getAllByRole('button', { name: 'Get started' })[0])
    expect(screen.getByText('Register page')).toBeInTheDocument()
  })

  it('links existing users to log in', async () => {
    const user = userEvent.setup()
    renderHome()
    await user.click(screen.getAllByRole('link', { name: /already have an account/i })[0])
    expect(screen.getByText('Login page')).toBeInTheDocument()
  })

  it('shows the trips list to signed-in users', () => {
    auth.user = { user_id: 'u1', email: 'lee@example.com', display_name: 'Lauren' }
    renderHome()
    expect(screen.getByText('Trips list')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'How it works' })).not.toBeInTheDocument()
  })
})
