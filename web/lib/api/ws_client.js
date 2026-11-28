const MAX = 4 * 1024 * 1024
const VERSION = 'v0'

export class WSClosed extends Error {
    constructor(code) {
        super(`[ws] closed (${code})`)
        this.code = code
    }
}


export class WSClient {
    static async connect(url, token='') {
        const c = new WSClient(url, token)
        c.account = (await c.wait('account')).account
        return c
    }

    constructor(url, token) {
        this.seq = 0
        this.msg = null // wating for chunk data for this messge
        this.i = 0 // waiting for chunk data for this.msg.blobs[this.i]
        this.n = 0 // amout of chunk data currently read
        this.chunks = [] // currently collected chunks of data
        this.futures = new Map()
        this.lock = Promise.resolve()
        const ws = this.ws = new WebSocket(url, [VERSION, token])
        ws.binaryType = 'arraybuffer'
        ws.onmessage = ({data}) => {
            try { this.handle(data) } catch (e) { ws.close() }
        }
        this.closed = new Promise(resolve => {
            ws.onclose = ({code}) => {
                const e = new WSClosed(code)
                this.futures.forEach(a => a.forEach(w => w.reject(e)))
                this.futures.clear()
                resolve(code)
            }
        })
    }

    handle(data) {
        const dispatch = m => {
            for (const k of [m.reply, m.cmd]) {
                (this.futures.get(k) || []).forEach(w => w.resolve(m))
                this.futures.delete(k)
            }
        }
        if (typeof data === 'string') {
            if (this.msg !== null) throw new Error('Expected more data blobs')
            const msg = JSON.parse(data)
            if (msg.blobs?.length) this.msg = msg; else dispatch(msg)
        } else {
            const blob = this.msg.blobs[this.i]
            this.chunks.push(data)
            this.n += data.byteLength
            if (this.n > blob.size) throw new Error('overflow')
            if (this.n < blob.size) return // Wait for more data blobs
        // got our final chunk for this blob's data
            blob.data = new Blob(this.chunks)
            this.chunks = []
            this.n = 0
        // Are we done with all blobs?
            if (++this.i === this.msg.blobs.length) {
                dispatch(this.msg)
                this.msg = null
                this.i = 0
            }
        }
    }

    wait(key) {
        return new Promise((resolve, reject) => {
            const a = this.futures.get(key) || []
            a.push({resolve, reject})
            this.futures.set(key, a)
        })
    }

    async call(msg) {
        return this.wait(this.send(msg)) // send is syncronous so seq is recieved before anything is sent
    }

    send(msg) {
        const size = d => d.size ?? d.byteLength
        const seq = ++this.seq
        const send_blobs = msg.blobs || [] // [{data: Blob|Uint8Array|ArrayBuffer, ext?, sync?}]
        const blobs = send_blobs.length? send_blobs.map(({data, ...b}) => ({...b, size: size(data)})): undefined
        if (this.ws.readyState !== 1) throw new Error('[ws] not open')
        this.ws.send(JSON.stringify({...msg, seq, blobs}))
        for (const {data} of send_blobs) for (let i = 0; !i || i < size(data); i += MAX) this.ws.send(data.slice(i, i + MAX))
        return seq
    }

    close() {
        this.ws.close()
    }
}
