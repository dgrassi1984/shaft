import worker, { Channel as Mailbox, Registry as Directory } from '../worker.js'

export class Channel extends Mailbox {
  now() {
    return this.testTime ?? Number(this.env.TEST_NOW || super.now())
  }

  // Rows the last request wrote, from the cursors SQLite storage returns.
  async request(req) {
    const exec = this.sql
    const cursors = []
    this.sql = { exec: (...args) => { const c = exec.exec(...args); cursors.push(c); return c } }
    try {
      return await super.request(req)
    } finally {
      this.sql = exec
      this.written = cursors.reduce((n, c) => n + c.rowsWritten, 0)
    }
  }

  async advance(to) {
    this.testTime = to
    await this.alarm()
  }

  async inspect() {
    const { written } = this
    return { alarm: await this.ctx.storage.getAlarm(), state: this.load()?.state ?? null, written }
  }
}

export class Registry extends Directory {
  now() {
    return Number(this.env.TEST_NOW || super.now())
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url)
    if (url.pathname === '/_test/channel') {
      const stub = env.CHANNELS.getByName(url.searchParams.get('id'))
      const at = url.searchParams.get('at')
      if (at !== null) await stub.advance(Number(at))
      return Response.json(await stub.inspect())
    }
    if (request.headers.has('x-test-forbid-storage')) {
      const trap = {
        ID_SECRET: env.ID_SECRET, ADMIN_PUBLIC_KEY: env.ADMIN_PUBLIC_KEY,
        get CHANNELS() { throw new Error('Channel accessed') },
        get REGISTRY() { throw new Error('Registry accessed') },
      }
      return worker.fetch(request, trap)
    }
    return worker.fetch(request, env)
  },
}
