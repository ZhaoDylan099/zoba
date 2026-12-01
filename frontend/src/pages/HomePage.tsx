import { useAuth } from '../auth/AuthContext'
import { Loading } from '../components/ui'
import LandingPage from './LandingPage'
import TripsPage from './TripsPage'

// "/" is the landing page for signed-out visitors and the trips list otherwise.
export default function HomePage() {
  const { user, loading } = useAuth()
  if (loading) return <Loading />
  return user ? <TripsPage /> : <LandingPage />
}
