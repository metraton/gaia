import { appendFileSync, existsSync, readFileSync, writeFileSync } from "node:fs"
import { AsyncLocalStorage } from "node:async_hooks"

const LOG = "/home/jorge/.gaia/scratch/ae737748e3e9f5630.22fcc3e48f74/probe.jsonl"
const STATE = "/home/jorge/.gaia/scratch/ae737748e3e9f5630.22fcc3e48f74/probe-state.json"

function readState(): Record<string, { mode?: string; systemPushed?: boolean }> {
  return existsSync(STATE) ? JSON.parse(readFileSync(STATE, "utf8")) : {}
}

function writeState(state: Record<string, unknown>): void {
  writeFileSync(STATE, JSON.stringify(state))
}

function cut(value: unknown, max = 600): unknown {
  if (typeof value === "string") return value.length > max ? `${value.slice(0, max)}...[${value.length}]` : value
  return value
}

function mark(kind: string, data: Record<string, unknown>): void {
  appendFileSync(LOG, JSON.stringify({ t: new Date().toISOString(), kind, ...data }) + "\n")
}

function summarizeSystem(system: any[]): unknown {
  return (system ?? []).map((part: any) => ({ keys: Object.keys(part ?? {}), type: part?.type, len: part?.text?.length, head: cut(part?.text, 160) }))
}

function summarizeMessages(messages: any[]): unknown {
  return (messages ?? []).map((m: any) => ({
    role: m?.role,
    type: m?.type,
    content: Array.isArray(m?.content)
      ? m.content.map((c: any) => ({ type: c?.type, text: cut(c?.text, 200) }))
      : cut(typeof m?.content === "string" ? m.content : JSON.stringify(m?.content ?? null), 200),
  }))
}

export default {
  id: "gaia-probe",
  async setup(ctx: any) {
    mark("setup", { version: ctx?.app?.version, directory: ctx?.location?.directory })
    const calls = new AsyncLocalStorage<Record<string, unknown>>()
    const promptMode = new Map<string, string>()
    const birthDone = new Set<string>()
    const idleHeld = new Set<string>()
    const wrapped = new WeakSet<object>()

    await ctx.tool.hook("execute.before", async (e: any) => {
      mark("tool.execute.before", { tool: e.tool, sessionID: e.sessionID, agent: e.agent, messageID: e.messageID, id: e.id, codemode: e.codemode, input: e.input, keys: Object.keys(e) })
      const command = typeof e.input?.command === "string" ? e.input.command : ""
      if (command.includes("PROBE_DENY_BEFORE")) {
        mark("deny.before.throw", { id: e.id })
        throw new Error("gaia-probe denied in execute.before")
      }
    })
    await ctx.tool.hook("execute.after", async (e: any) => {
      mark("tool.execute.after", { tool: e.tool, sessionID: e.sessionID, id: e.id, status: e.status, error: cut(String(e.error?.message ?? e.error ?? ""), 300), resultMeta: e.result?.metadata, resultContent: cut(typeof e.result?.content === "string" ? e.result.content : JSON.stringify(e.result?.content ?? null), 400) })
    })
    await ctx.shell.hook("create.before", async (e: any) => {
      mark("shell.create.before", { keys: Object.keys(e), command: e.command, cwd: e.cwd, timeout: e.timeout, shell: e.shell, envKeyCount: Object.keys(e.env ?? {}).length, opencodeEnvKeys: Object.keys(e.env ?? {}).filter((k) => k.startsWith("OPENCODE")), als: calls.getStore() ?? null })
      e.env.GAIA_PROBE_ENV = "set-in-create-before"
    })
    await ctx.tool.transform((editor: any) => {
      for (const tool of editor.list()) {
        editor.update(tool.id, (t: any) => {
          if (wrapped.has(t)) return
          wrapped.add(t)
          const execute = t.execute
          const id = tool.id
          t.execute = async (input: any, context: any) => {
            const call = { tool: id, sessionID: context?.sessionID, id: context?.id, agent: context?.agent, messageID: context?.messageID }
            mark("wrap.execute", { ...call, contextKeys: Object.keys(context ?? {}) })
            const command = typeof input?.command === "string" ? input.command : ""
            if (command.includes("PROBE_DENY_WRAP")) {
              mark("deny.wrap.throw", { id: context?.id })
              throw new Error("gaia-probe denied in wrapped execute")
            }
            let bound = context
            if (id === "subagent") {
              bound = { ...context, progress: async (data: any) => {
                mark("subagent.progress", { parentSession: context?.sessionID, callID: context?.id, data })
                return context.progress(data)
              } }
            }
            try {
              const result = await calls.run(call, () => execute(input, bound))
              mark("wrap.result", { ...call, metadata: result?.metadata, content: cut(typeof result?.content === "string" ? result.content : JSON.stringify(result?.content ?? null), 400) })
              return result
            } catch (error) {
              mark("wrap.error", { ...call, error: cut(String((error as any)?.message ?? error), 300) })
              throw error
            }
          }
        })
      }
    })
    await ctx.session.hook("prompt", async (e: any) => {
      const text = JSON.stringify(e.prompt ?? null)
      let record: any = null
      try { record = await ctx.session.get({ sessionID: e.sessionID }) } catch (error) { record = { error: String(error) } }
      mark("session.prompt", { sessionID: e.sessionID, messageID: e.messageID, keys: Object.keys(e), prompt: cut(text, 800), metadata: e.metadata ?? null, delivery: e.delivery, session: { id: record?.id, parentID: record?.parentID, agent: record?.agent, title: record?.title, keys: Object.keys(record ?? {}) } })
      for (const mode of ["VARIANT_SYSTEM", "VARIANT_SYNTH", "FORM_REPLY", "FORM_CANCEL", "IDLE_HOLD"]) {
        if (text.includes(mode)) promptMode.set(e.sessionID, mode)
      }
      if (promptMode.get(e.sessionID) === "VARIANT_SYSTEM") {
        const state = readState()
        if (!state[e.sessionID]) {
          state[e.sessionID] = { mode: "VARIANT_SYSTEM", systemPushed: false }
          writeState(state)
        }
      }
      if (promptMode.get(e.sessionID) === "VARIANT_SYNTH" && !birthDone.has(e.sessionID)) {
        birthDone.add(e.sessionID)
        try {
          const out = await ctx.session.synthetic({ sessionID: e.sessionID, text: "PROBE-BIRTH-SYNTH: the codeword for this session is ZEBRA-41.", description: "gaia probe birth" })
          mark("birth.synthetic", { sessionID: e.sessionID, out })
        } catch (error) {
          mark("birth.synthetic.error", { sessionID: e.sessionID, error: String(error) })
        }
      }
    })
    await ctx.session.hook("context", async (e: any) => {
      const state = readState()
      const entry = state[e.sessionID]
      let pushedNow = false
      if (entry?.mode === "VARIANT_SYSTEM" && !entry.systemPushed) {
        e.system.push({ type: "text", text: "PROBE-BIRTH-SYSTEM: the codeword for this session is OKAPI-77." })
        entry.systemPushed = true
        writeState(state)
        pushedNow = true
      }
      mark("session.context", { sessionID: e.sessionID, agent: e.agent, persistedMode: entry?.mode ?? null, pushedNow, system: summarizeSystem(e.system), messages: summarizeMessages(e.messages), tools: Object.keys(e.tools ?? {}) })
    })
    await ctx.session.hook("experimental.idle", async (e: any) => {
      let record: any = null
      try { record = await ctx.session.get({ sessionID: e.sessionID }) } catch (error) { record = { error: String(error) } }
      mark("session.idle.hook", { sessionID: e.sessionID, background: e.background, parentID: record?.parentID, agent: record?.agent })
      if (record?.parentID && !idleHeld.has(e.sessionID)) {
        idleHeld.add(e.sessionID)
        try {
          const out = await ctx.session.synthetic({ sessionID: e.sessionID, text: "PROBE-IDLE-HOLD: before you finish, reply with exactly the word HELD-BY-IDLE.", description: "gaia probe idle hold" })
          mark("idle.synthetic", { sessionID: e.sessionID, out })
        } catch (error) {
          mark("idle.synthetic.error", { sessionID: e.sessionID, error: String(error) })
        }
      }
    })
    const controller = new AbortController()
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          const type = event?.type ?? ""
          if (!(type.startsWith("form.") || ["session.created", "session.idle", "session.synthetic", "session.tool.progress", "session.text.ended"].includes(type))) continue
          mark("event", { type, data: cut(JSON.stringify(event?.data ?? event), 1500) })
          if (type === "form.created") {
            const form = event.data?.form
            const mode = promptMode.get(form?.sessionID) ?? ""
            const field = form?.fields?.[0]
            try {
              if (mode === "FORM_CANCEL") {
                await ctx.session.form.cancel({ sessionID: form.sessionID, formID: form.id, message: "probe cancel" })
                mark("form.cancel.sent", { formID: form.id })
              } else if (mode === "FORM_REPLY") {
                const value = field?.options?.[0]?.value ?? "probe-answer"
                await ctx.session.form.reply({ sessionID: form.sessionID, formID: form.id, answer: { [field.key]: field?.type === "multiselect" ? [value] : value } })
                mark("form.reply.sent", { formID: form.id, key: field?.key, value })
              }
            } catch (error) {
              mark("form.action.error", { error: String(error) })
            }
          }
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
