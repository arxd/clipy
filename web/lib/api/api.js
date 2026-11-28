import { WSClient, WSClosed } from './ws_client.js'

const BAD_TOKEN = 4401 // close code the server sends for an invalid token

export class Api {
    constructor(url, token) {
        this.url = url
        this.token = token
        this.client = null
        this.node = this._link('connecting') // connecting | online | offline | logout (terminal)
        this._run()
    }

    get state() { return this.node.state }

    _link(state) {
        const n = {state}
        n.next = new Promise(r => n.end = r)
        return n
    }

    _set(s) {
        if (s === this.state || this.state === 'logout') return
        const old = this.node
        this.node = this._link(s)
        old.end(this.node)
        if (s === 'logout') this.node.end(null)
    }

    /// The current state, then every change.
    /// Components pass an AbortSignal so a waiting listener stops on unmount.
    async *states(signal) {
        const stop = new Promise(r => signal?.addEventListener('abort', () => r(null)))
        for (let n = this.node; n && !signal?.aborted; n = await Promise.race([n.next, stop])) yield n.state
    }

    // waits until online (now or after a reconnect); rejects if logged out
    async online() {
        for await (const s of this.states()) if (s === 'online') return this
        throw new Error('logged out')
    }

    async _run() {   
        for (let code, backoff = 1; this.state !== 'logout'; backoff = Math.min(backoff * 2, 30)) {
            const c = await WSClient.connect(this.url, this.token).catch(e => e)
            if (c instanceof Error) code = c instanceof WSClosed ? c.code : BAD_TOKEN
            else {
                this.client = c
                backoff = 1
                if (this.state === 'logout') c.close(); else this._set('online')
                code = await c.closed
                this.client = null
            }
            this._set(code === BAD_TOKEN? 'logout': 'offline')
            if (this.state === 'logout') break;
            await new Promise(r => setTimeout(r, backoff * 1000 * (0.5 + Math.random())))  
        }
    }

    logout() {
        this._set('logout')
        this.client?.close()
    }

    async call(msg) {
        if (!this.client) throw new Error(`not online (${this.state})`)
        return this.client.call(msg)
    }

// API methods

    ping(msg) { return this.call({...msg, cmd: 'ping'}) }
}
