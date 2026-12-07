import type { CoachMessage } from '../api/types.ts'
import { useRevealText } from '../hooks/useRevealText.ts'

interface Props {
  message: CoachMessage
  /** Reveal word by word (false: show at once). */
  animate: boolean
  onRevealed: (id: string) => void
}

export function ChatMessage({ message, animate, onRevealed }: Props) {
  const shown = useRevealText(message.text, animate, () => onRevealed(message.id))
  const isCoach = message.role === 'coach'
  return (
    <li className={`msg msg-${message.role}`}>
      {isCoach && <img src="/img/alaska-tail.svg" alt="" className="msg-avatar" width="16" height="20" />}
      <p className="msg-bubble">
        <span className="sr-only">{isCoach ? 'Coach: ' : 'You: '}</span>
        {/* While revealing, the full text is read once from the dialog (focus or live region). */}
        <span aria-hidden={animate || undefined}>{shown}</span>
        {animate && <span className="sr-only">{message.text}</span>}
      </p>
    </li>
  )
}
