import { appendFileSync } from "node:fs"

const LOG = "/home/jorge/.gaia/scratch/aff04681553485b6e.ff9230b7ae35/desktop-form.jsonl"
const TRIGGER = "GAIA_FORM_CHECK"
const WAIT_MS = 5 * 60 * 1000

type Outcome = { kind: "replied"; answer: unknown; at: string } | { kind: "cancelled"; data: unknown; at: string } | { kind: "timeout"; at: string }

function mark(kind: string, data: Record<string, unknown>): void {
  appendFileSync(LOG, JSON.stringify({ t: new Date().toISOString(), kind, ...data }) + "\n")
}

const FORMS = [
  {
    step: "pick",
    title: "Gaia probe 1 of 3: pick one option",
    fields: [{ key: "pick", type: "string", title: "Pick one", description: "Choose exactly one of the options below.", options: [
      { value: "alpha", label: "alpha" },
      { value: "bravo", label: "bravo" },
      { value: "charlie", label: "charlie" },
    ], custom: false }],
  },
  {
    step: "text",
    title: "Gaia probe 2 of 3: type a text",
    fields: [{ key: "text", type: "string", title: "Type a text", description: "Type any short text and submit it.", placeholder: "type here" }],
  },
  {
    step: "cancel",
    title: "Gaia probe 3 of 3: CANCEL this form",
    fields: [{ key: "cancel", type: "string", title: "Do not answer", description: "Cancel or dismiss this form instead of answering it.", options: [
      { value: "yes", label: "yes" },
      { value: "no", label: "no" },
    ], custom: false }],
  },
]

export default {
  id: "gaia-form-probe",
  async setup(ctx: any) {
    mark("setup", { version: ctx?.app?.version ?? null, directory: ctx?.location?.directory ?? null, pid: process.pid, argv: process.argv, ctxKeys: Object.keys(ctx ?? {}) })
    const started = new Set<string>()
    const outcomes = new Map<string, Outcome>()
    const waiters = new Map<string, (outcome: Outcome) => void>()

    function settle(formID: string, outcome: Outcome): void {
      outcomes.set(formID, outcome)
      const resolve = waiters.get(formID)
      if (resolve) {
        waiters.delete(formID)
        resolve(outcome)
      }
    }

    function waitFor(formID: string): Promise<Outcome> {
      const known = outcomes.get(formID)
      if (known) return Promise.resolve(known)
      return new Promise((resolve) => {
        const timer = setTimeout(() => settle(formID, { kind: "timeout", at: new Date().toISOString() }), WAIT_MS)
        waiters.set(formID, (outcome) => {
          clearTimeout(timer)
          resolve(outcome)
        })
      })
    }

    async function runSequence(sessionID: string): Promise<void> {
      for (const spec of FORMS) {
        let info: any
        try {
          info = await ctx.session.form.create({ sessionID, title: spec.title, metadata: { source: "gaia-form-probe", step: spec.step }, fields: spec.fields })
        } catch (error) {
          mark("form.create.error", { step: spec.step, sessionID, error: String((error as any)?.message ?? error) })
          continue
        }
        const formID = info?.id
        mark("form.create.returned", { step: spec.step, sessionID, formID, info })
        if (!formID) continue
        const outcome = await waitFor(formID)
        mark("form.outcome", { step: spec.step, sessionID, formID, outcome })
        try {
          mark("form.get.after", { step: spec.step, formID, detail: await ctx.session.form.get({ sessionID, formID }) })
        } catch (error) {
          mark("form.get.error", { step: spec.step, formID, error: String((error as any)?.message ?? error) })
        }
      }
      mark("sequence.done", { sessionID })
    }

    await ctx.session.hook("prompt", async (e: any) => {
      const text = JSON.stringify(e.prompt ?? null)
      mark("session.prompt", { sessionID: e.sessionID, messageID: e.messageID, triggered: text.includes(TRIGGER) })
      if (text.includes(TRIGGER) && !started.has(e.sessionID)) {
        started.add(e.sessionID)
        void runSequence(e.sessionID).catch((error) => mark("sequence.error", { error: String(error) }))
      }
    })

    const controller = new AbortController()
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          const type: string = event?.type ?? ""
          const data: any = event?.data ?? event
          if (type.startsWith("form.") || type.startsWith("session.execution.") || type === "session.idle" || type === "session.created") {
            mark("event", { type, data })
          }
          if (type === "form.replied" && data?.id) settle(data.id, { kind: "replied", answer: data.answer, at: new Date().toISOString() })
          if (type === "form.cancelled" && data?.id) settle(data.id, { kind: "cancelled", data, at: new Date().toISOString() })
        }
      } catch (error) {
        if (!controller.signal.aborted) mark("event.stream.error", { error: String(error) })
      }
    })()
    mark("registered", {})
    return () => {
      controller.abort()
      mark("cleanup", {})
    }
  },
}
