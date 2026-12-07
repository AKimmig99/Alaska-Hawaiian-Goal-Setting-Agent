import { createContext, useContext } from 'react'

/** False while an admin has turned the coach off (lib/coach-availability.ts). Provided by App. */
export const CoachAvailableContext = createContext(true)

export const useCoachAvailable = (): boolean => useContext(CoachAvailableContext)
