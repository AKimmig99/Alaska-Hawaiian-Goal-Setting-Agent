/** Neutral "typing" dots. Screen readers hear one plain line, not a claim of analysis. */
export function TypingIndicator() {
  return (
    <li className="msg msg-coach msg-typing">
      <img src="/img/alaska-tail.svg" alt="" className="msg-avatar" width="16" height="20" />
      <p className="msg-bubble typing-bubble">
        <span className="dots" aria-hidden="true">
          <span />
          <span />
          <span />
        </span>
        <span className="sr-only">Coach is typing</span>
      </p>
    </li>
  )
}
