import type { AdminMainSection } from './adminUtils.ts'

const PATHS: Record<AdminMainSection, string> = {
  Overview: 'M3 3h8v8H3zM13 3h8v5h-8zM13 10h8v11h-8zM3 13h8v8H3z',
  'Reviews & Comms': 'M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.73 21a2 2 0 0 1-3.46 0',
  'Officer & User Management': 'M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM2 21v-1a6 6 0 0 1 6-6h2a6 6 0 0 1 6 6v1M16 3.5a4 4 0 0 1 0 7.500M18 14.500a6 6 0 0 1 4 5.500v1',
  'Grievance Operations': 'M6 2h9l5 5v15H6zM14 2v6h6M9 13h8M9 17h8',
  'AI Intelligence & Control': 'M7 7h10v10H7zM10 2v5M14 2v5M10 17v5M14 17v5M2 10h5M2 14h5M17 10h5M17 14h5',
  'Security & Audit': 'M12 2l8 3v6c0 5-3.500 9-8 11-4.500-2-8-6-8-11V5zM8.500 12l2.500 2.500 4.500-5',
  'Configuration & Analytics': 'M4 6h10M18 6h2M4 12h2M10 12h10M4 18h12M16 4v4M8 10v4M18 16v4',
  'Operations & AI': 'M3 4h18v16H3zM7 9l3 3-3 3M13 15h4',
}

export function NavIcon({ section }: { section: AdminMainSection }) {
  return (
    <svg
      className="ad-nav-icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={PATHS[section]} />
    </svg>
  )
}