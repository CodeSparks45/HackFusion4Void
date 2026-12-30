import type { DashboardLang } from './citizenDashboardCopy.ts'
import { POLISH } from './citizenPolishCopy.ts'

interface CitizenHowItWorksProps {
  lang: DashboardLang
}

/** Three-step guide shown wherever a citizen has nothing yet, so a blank section still teaches the flow. */
export function CitizenHowItWorks({ lang }: CitizenHowItWorksProps) {
  const copy = POLISH[lang] ?? POLISH.en
  return (
    <section className="cz-how" aria-label={copy.howTitle}>
      <h3 className="cz-how-title">{copy.howTitle}</h3>
      <ol className="cz-how-list">
        {copy.howSteps.map((step) => (
          <li key={step.title} className="cz-how-step">
            <strong>{step.title}</strong>
            <span>{step.body}</span>
          </li>
        ))}
      </ol>
    </section>
  )
}
