import { appendFileSync } from "node:fs"

const LOG = process.env.GAIA_PROBE_LOG ?? "/home/jorge/.gaia/scratch/acb41528eebce2767.c879137e58b6/measure.jsonl"
const MODES = ["IDLE_HOLD", "STEP_HOLD", "COMPACT_NOW"]

function cut(value: unknown, max = 600): unknown {
  if (typeof value === "string") return value.length > max ? `${value.slice(0, max)}...[${value.length}]` : value
  return value
}

function mark(kind: string, data: Record<string, unknown>): void {
  appendFileSync(LOG, JSON.stringify({ t: new Date().toISOString(), kind, ...data }) + "\n")
}

function roles(messages: any[]): unknown {
  return (messages ?? []).map((m: any) => m?.role ?? m?.type)
}

export default {
  id: "gaia-probe-261",
  async setup(ctx: any) {
    mark("setup", { version: ctx?.app?.version, directory: ctx?.location?.directory, pid: process.pid, argv: process.argv })
    const held = new Set<string>()
    const streamed = new Map<string, number>()
    let runMode = ""

    async function lineage(sessionID: string): Promise<{ parentID?: string; depth: number; agent?: string }> {
      let depth = 0
      let record: any = await ctx.session.get({ sessionID }).catch(() => null)
      const first = record
      while (record?.parentID && depth < 5) {
        depth += 1
        record = await ctx.session.get({ sessionID: record.parentID }).catch(() => null)
      }
      return { parentID: first?.parentID, depth, agent: first?.agent }
    }

    await ctx.tool.hook("execute.before", async (e: any) => {
      mark("tool.execute.before", { tool: e.tool, sessionID: e.sessionID, id: e.id, input: cut(JSON.stringify(e.input ?? null), 400) })
    })
    await ctx.tool.hook("execute.after", async (e: any) => {
      mark("tool.execute.after", { tool: e.tool, sessionID: e.sessionID, id: e.id, status: e.status, resultMeta: e.result?.metadata, resultContent: cut(typeof e.result?.content === "string" ? e.result.content : JSON.stringify(e.result?.content ?? null), 400) })
    })
    await ctx.tool.transform((editor: any) => {
      editor.update("subagent", (t: any) => {
        const execute = t.execute
        t.execute = async (input: any, context: any) => {
          const where = await lineage(context?.sessionID)
          mark("subagent.call", { parentSession: context?.sessionID, callID: context?.id, callerDepth: where.depth, input: cut(JSON.stringify(input ?? null), 400) })
          const bound = { ...context, progress: async (data: any) => {
            mark("subagent.progress", { parentSession: context?.sessionID, callID: context?.id, data })
            return context.progress(data)
          } }
          const result = await execute(input, bound)
          mark("subagent.result", { parentSession: context?.sessionID, callID: context?.id, metadata: result?.metadata, content: cut(typeof result?.content === "string" ? result.content : JSON.stringify(result?.content ?? null), 400) })
          return result
        }
      })
    })
    await ctx.session.hook("prompt", async (e: any) => {
      const text = JSON.stringify(e.prompt ?? null)
      const where = await lineage(e.sessionID)
      mark("session.prompt", { sessionID: e.sessionID, depth: where.depth, parentID: where.parentID, agent: where.agent, prompt: cut(text, 500) })
      if (where.depth === 0) {
        for (const mode of MODES) if (text.includes(mode)) runMode = mode
      }
      if (text.includes("COMPACT_NOW")) {
        try {
          const out = await ctx.session.compact({ sessionID: e.sessionID })
          mark("compact.requested", { sessionID: e.sessionID, out })
        } catch (error) {
          mark("compact.error", { sessionID: e.sessionID, error: String(error) })
        }
      }
    })
    await ctx.session.hook("context", async (e: any) => {
      mark("session.context", { sessionID: e.sessionID, agent: e.agent, system: (e.system ?? []).length, messages: roles(e.messages) })
    })
    await ctx.session.hook("compaction", async (e: any) => {
      mark("session.compaction.hook", { keys: Object.keys(e ?? {}), sessionID: e.sessionID, agent: e.agent, system: (e.system ?? []).length, messages: roles(e.messages), model: e.model })
    })
    await ctx.session.hook("experimental.idle", async (e: any) => {
      const where = await lineage(e.sessionID)
      mark("session.idle.hook", { keys: Object.keys(e ?? {}), sessionID: e.sessionID, background: e.background, depth: where.depth, parentID: where.parentID, runMode })
      if (runMode === "IDLE_HOLD" && where.depth > 0 && !held.has(e.sessionID)) {
        held.add(e.sessionID)
        try {
          const out = await ctx.session.synthetic({ sessionID: e.sessionID, text: "PROBE-IDLE-HOLD: before you finish, reply with exactly the word HELD-BY-IDLE.", description: "gaia probe idle hold" })
          mark("idle.synthetic", { sessionID: e.sessionID, depth: where.depth, out })
        } catch (error) {
          mark("idle.synthetic.error", { sessionID: e.sessionID, error: String(error) })
        }
      }
    })
    await ctx.session.hook("experimental.step", async (e: any) => {
      const where = await lineage(e.sessionID)
      mark("session.step.hook", { keys: Object.keys(e ?? {}), sessionID: e.sessionID, first: e.first, messages: (e.messages ?? []).length, depth: where.depth, runMode })
      if (runMode === "STEP_HOLD" && where.depth > 0 && !held.has(e.sessionID)) {
        held.add(e.sessionID)
        e.messages.push({ text: "PROBE-STEP-HOLD: before you finish, reply with exactly the word HELD-BY-STEP.", description: "gaia probe step hold" })
        mark("step.pushed", { sessionID: e.sessionID, depth: where.depth })
      }
    })
    const controller = new AbortController()
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          const type = event?.type ?? ""
          if (type.includes("delta") || type.endsWith(".streamed")) {
            streamed.set(type, (streamed.get(type) ?? 0) + 1)
            continue
          }
          if (!(type.startsWith("session.") || type.startsWith("form.") || type.startsWith("subagent") || type.startsWith("background"))) continue
          mark("event", { type, data: cut(JSON.stringify(event?.data ?? event), 1200) })
        }
      } catch (error) {
        if (!controller.signal.aborted) mark("event.stream.error", { error: String(error) })
      }
    })()
    mark("registered", {})
    return () => {
      controller.abort()
      mark("cleanup", { streamedCounts: Object.fromEntries(streamed) })
    }
  },
}
