import heartIcon from '@alaskaairux/icons/dist/icons/interface/heart-stroke.mjs'
import { Icon } from './Icon'
import type { ReactNode } from 'react'

/** FR33: an instrument of support, not assessment. Shown on both team views. */
export function SupportDisclosure({ children }: { children?: ReactNode }) {
  return (
    <aside className="panel panel-tint support-note" aria-labelledby="support-title">
      <Icon icon={heartIcon} className="support-icon" />
      <div>
        <h2 id="support-title" className="panel-title">
          An instrument of support, not assessment
        </h2>
        <p>
          This shows what your team wants to build, from the goals they've submitted. It isn't a measure of anyone's
          performance, and it doesn't show who has or hasn't used this app. Performance is reviewed through Alaska's review
          and calibration process.
        </p>
        {children}
      </div>
    </aside>
  )
}
