import { useEffect, useRef, useState } from 'react'
import { checkLimit, type LimitedField } from '../lib/goal-form.ts'

interface Props {
  id: string
  text: string
  field: LimitedField
}

/** Visible "312 / 500" count. A separate polite live region speaks only when crossing into near or over. */
export function FieldCounter({ id, text, field }: Props) {
  const c = checkLimit(text, field)
  const prev = useRef(c.state)
  const [announcement, setAnnouncement] = useState('')

  useEffect(() => {
    if (c.state !== prev.current) {
      if (c.state === 'near') setAnnouncement(`${c.remaining} characters left of ${c.max}.`)
      else if (c.state === 'over') setAnnouncement(`${-c.remaining} characters over the ${c.max} limit.`)
      else setAnnouncement('')
      prev.current = c.state
    }
  }, [c.state, c.remaining, c.max])

  return (
    <>
      <span id={id} className={`counter counter-${c.state}`}>
        <span className="sr-only">Characters used: </span>
        {c.count.toLocaleString('en-US')} / {c.max.toLocaleString('en-US')}
        {c.state === 'near' && ' · near the limit'}
      </span>
      <span className="sr-only" aria-live="polite">
        {announcement}
      </span>
    </>
  )
}
