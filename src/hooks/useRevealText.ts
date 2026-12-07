import { useEffect, useRef, useState } from 'react'

const MS_PER_WORD = 32

/**
 * Reveals `text` word by word while `active`, then calls `onDone` once. When inactive (already
 * revealed, or reduced motion) the full text shows at once. A message's text never changes,
 * so the timer runs once per activation.
 */
export function useRevealText(text: string, active: boolean, onDone: () => void): string {
  const words = text.split(' ')
  const [count, setCount] = useState(active ? 0 : words.length)
  const total = useRef(words.length)
  const done = useRef(onDone)
  total.current = words.length
  done.current = onDone

  useEffect(() => {
    if (!active) return
    let n = 0
    const timer = window.setInterval(() => {
      n += 1
      setCount(n)
      if (n >= total.current) {
        window.clearInterval(timer)
        done.current()
      }
    }, MS_PER_WORD)
    return () => window.clearInterval(timer)
  }, [active])

  return active ? words.slice(0, count).join(' ') : text
}
