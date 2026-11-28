import { useState } from 'preact'
import { Api } from './api.js'

export const api = new Api();

export function useApiState() {
    const [state, setState] = useState(api.state)

    useEffect(() => {
        const controller = new AbortController()
        (async () => {
            for await (const state of api.states(controller.signal)) setState(state)
        })()
        return () => controller.abort()
    }, [])

    return state
}
