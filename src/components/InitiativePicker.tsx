import checkIcon from '@alaskaairux/icons/dist/icons/interface/checkmark-lg.mjs'
import { Icon } from './Icon'
import { INITIATIVES, type Initiative } from '../data/career-runway.ts'

interface Props {
  value: readonly Initiative[]
  onChange: (next: Initiative[]) => void
}

export function InitiativePicker({ value, onChange }: Props) {
  const toggle = (i: Initiative) => {
    const next = value.includes(i) ? value.filter((x) => x !== i) : [...value, i]
    onChange(INITIATIVES.filter((x) => next.includes(x)))
  }
  return (
    <fieldset className="field">
      <legend className="field-label">
        Initiatives <span className="optional">Optional</span>
      </legend>
      <div className="check-chips">
        {INITIATIVES.map((i) => (
          <label key={i} className="check-chip">
            <input type="checkbox" checked={value.includes(i)} onChange={() => toggle(i)} />
            <span className="check-chip-body">
              <Icon icon={checkIcon} className="check-icon" />
              {i}
            </span>
          </label>
        ))}
      </div>
    </fieldset>
  )
}
