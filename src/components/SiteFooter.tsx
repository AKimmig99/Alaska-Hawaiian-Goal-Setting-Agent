import { SourcesStrip } from './SourcesStrip.tsx'

interface Props {
  onReset: () => void
  /** Present only when the person is signed in (OIDC). */
  onSignOut?: () => void
}

export function SiteFooter({ onReset, onSignOut }: Props) {
  return (
    <footer className="site-footer">
      <p>
        Illustrative prototype. People are fictional, and goals shown as submitted in Career Runway are mock data. Category, initiative, SMART and career-stage text is
        quoted from Alaska's Career Runway form, Guide to Writing SMART Goals and career framework.
      </p>
      <SourcesStrip />
      <button type="button" className="text-button" onClick={onReset}>
        Reset demo
      </button>
      {onSignOut && (
        <button type="button" className="text-button" onClick={onSignOut}>
          Sign out
        </button>
      )}
    </footer>
  )
}
