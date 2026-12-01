import { NavLink, Route, Routes } from 'react-router-dom'
import AboutPage from './pages/AboutPage'
import AlertsPage from './pages/AlertsPage'
import EventPage from './pages/EventPage'
import MapPage from './pages/MapPage'

export default function App() {
  return (
    <div className="app">
      <nav className="topbar">
        <NavLink to="/" className="brand">
          <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden>
            <circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" strokeWidth="2" />
            <circle cx="12" cy="12" r="5" fill="none" stroke="currentColor" strokeWidth="2" opacity="0.6" />
            <circle cx="12" cy="12" r="1.8" fill="currentColor" />
          </svg>
          Sentinel
        </NavLink>
        <span className="tagline">Live GPS jamming &amp; spoofing detection</span>
        <div className="nav-links">
          <NavLink to="/" end>Live map</NavLink>
          <NavLink to="/alerts">Alerts</NavLink>
          <NavLink to="/about">Method</NavLink>
          <a href="/api/docs">API</a>
        </div>
      </nav>
      <Routes>
        <Route path="/" element={<MapPage />} />
        <Route path="/events/:id" element={<EventPage />} />
        <Route path="/alerts" element={<AlertsPage />} />
        <Route path="/about" element={<AboutPage />} />
      </Routes>
    </div>
  )
}
