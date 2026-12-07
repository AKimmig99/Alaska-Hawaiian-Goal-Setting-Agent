import type { Persona } from '../api/types.ts'

interface Props {
  personas: readonly Persona[]
  value: string
  onChange: (id: string) => void
}

export function PersonaSwitcher({ personas, value, onChange }: Props) {
  return (
    <div className="persona-switcher" role="group" aria-label="Demo person">
      {personas.map((p) => {
        const active = p.id === value
        return (
          <button
            key={p.id}
            type="button"
            className="persona-chip"
            aria-pressed={active}
            onClick={() => onChange(p.id)}
            title={`${p.firstName} ${p.lastName}, ${p.roleTitle}`}
          >
            <span className="avatar" aria-hidden="true">{p.initials}</span>
            <span className="persona-text">
              <span className="persona-name">{p.firstName}</span>
              <span className="persona-role">{p.roleTitle}</span>
            </span>
            <span className="sr-only">{`${p.lastName}, ${p.roleTitle}`}</span>
          </button>
        )
      })}
    </div>
  )
}
