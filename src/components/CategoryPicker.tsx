import { CATEGORIES, type Category } from '../data/career-runway.ts'

interface Props {
  name: string
  value: Category | null
  onChange: (c: Category | null) => void
}

export function CategoryPicker({ name, value, onChange }: Props) {
  return (
    <fieldset className="field">
      <legend className="field-label">
        Category <span className="optional">Optional</span>
      </legend>
      <div className="choice-cards">
        {CATEGORIES.map((c) => (
          <label key={c.value} className="choice-card">
            <input
              type="radio"
              name={name}
              value={c.value}
              checked={value === c.value}
              onChange={() => onChange(c.value)}
            />
            <span className="choice-body">
              <span className="choice-title">{c.value}</span>
              <span className="choice-hint">{c.hint}</span>
            </span>
          </label>
        ))}
      </div>
      {value !== null && (
        <button type="button" className="text-button clear-choice" onClick={() => onChange(null)}>
          Clear category
        </button>
      )}
    </fieldset>
  )
}
