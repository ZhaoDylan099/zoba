import { Link } from 'react-router-dom'
import { Button } from '../components/ui'

// Shown at "/" to signed-out visitors. Signed-in users get their trips instead
// (see Home in App.tsx), and invite links (/join/:token) skip this entirely.

const STEPS = [
  {
    icon: '🗺️',
    title: 'Create a trip',
    body: 'Pick a city and dates, then share the invite link with your group.',
  },
  {
    icon: '🗳️',
    title: 'Everyone weighs in',
    body: 'Each person adds what they want to do, so nobody has to dig through the group chat.',
  },
  {
    icon: '🧭',
    title: 'Get a plan that fits',
    body: 'Compare options, and the group ranking turns into a day-by-day itinerary.',
  },
  {
    icon: '🧳',
    title: 'Stay organized',
    body: 'Tasks, budget, and packing lists live in one place for the whole group.',
  },
]

function GetStarted() {
  return (
    <div className="flex flex-wrap items-center justify-center gap-3">
      <Link to="/register">
        <Button className="h-11 px-6 text-base">Get started</Button>
      </Link>
      <Link to="/login" className="text-sm font-medium text-stone-600 hover:text-stone-900">
        I already have an account →
      </Link>
    </div>
  )
}

export default function LandingPage() {
  return (
    <div className="bg-gradient-to-br from-brand-50 via-stone-50 to-orange-50">
      <section className="mx-auto max-w-3xl px-4 pt-16 pb-12 text-center sm:pt-24">
        <h1 className="text-4xl font-bold tracking-tight text-stone-900 sm:text-5xl">
          Plan group trips without the group-chat chaos.
        </h1>
        <p className="mx-auto mt-4 max-w-xl text-lg text-stone-600">
          Zoba collects everyone's preferences and turns them into an itinerary the whole group can agree on.
        </p>
        <div className="mt-8">
          <GetStarted />
        </div>
      </section>

      <section className="mx-auto max-w-5xl px-4 pb-16" aria-labelledby="how-it-works">
        <h2 id="how-it-works" className="mb-6 text-center text-sm font-semibold uppercase tracking-wide text-brand-700">
          How it works
        </h2>
        <ol className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {STEPS.map((s, i) => (
            <li key={s.title} className="rounded-2xl border border-stone-200 bg-white p-5 shadow-sm">
              <div className="flex items-center gap-2">
                <span className="text-2xl" aria-hidden>
                  {s.icon}
                </span>
                <span className="text-xs font-semibold text-stone-400">Step {i + 1}</span>
              </div>
              <h3 className="mt-3 font-semibold text-stone-900">{s.title}</h3>
              <p className="mt-1 text-sm text-stone-600">{s.body}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className="border-t border-stone-200 bg-white/60 px-4 py-14 text-center">
        <h2 className="text-2xl font-bold text-stone-900">Ready to get started?</h2>
        <p className="mt-2 mb-6 text-stone-600">Set up your first trip in a couple of minutes.</p>
        <GetStarted />
      </section>
    </div>
  )
}
