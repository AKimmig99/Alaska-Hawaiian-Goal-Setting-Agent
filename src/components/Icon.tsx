export interface AuroIcon {
  viewBox: string
  svg: string
}

interface PathData {
  d: string
  evenodd: boolean
}

const cache = new WeakMap<AuroIcon, PathData[]>()

// Auro icon modules are trusted package data; pull the path geometry out of
// the svg string and drop its inline style/fill so colour comes from CSS.
function pathsOf(icon: AuroIcon): PathData[] {
  let paths = cache.get(icon)
  if (!paths) {
    paths = [...icon.svg.matchAll(/<path\b([^>]*?)\/?>/g)].flatMap(([, attrs]) => {
      const d = /\sd="([^"]*)"/.exec(` ${attrs}`)?.[1]
      return d ? [{ d, evenodd: /fill-rule="evenodd"/.test(attrs) }] : []
    })
    cache.set(icon, paths)
  }
  return paths
}

export function Icon({ icon, className }: { icon: AuroIcon; className?: string }) {
  return (
    <svg
      viewBox={icon.viewBox}
      aria-hidden="true"
      focusable="false"
      className={className ? `icon ${className}` : 'icon'}
    >
      {pathsOf(icon).map((p) => (
        <path key={p.d} d={p.d} fillRule={p.evenodd ? 'evenodd' : undefined} clipRule={p.evenodd ? 'evenodd' : undefined} />
      ))}
    </svg>
  )
}
