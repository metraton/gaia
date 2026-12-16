import { AsyncLocalStorage } from "node:async_hooks"
import { GaiaOpenCodePlugin, orchestratorAsks } from "../plugin"

// OpenCode 2.0.32 promise API. Keep the runtime independent of npm imports.
type Call = { sessionID: string; id: string; agent: string; progress: (data: any) => Promise<void> }
type Registration = { dispose(): Promise<void> }
type Tool = { execute: (input: any, context: Call) => Promise<any> }
type Editor = { list(): { id: string }[]; update(id: string, fn: (tool: Tool) => void): void }
type Hook = (name: string, callback: (event: any) => Promise<void>) => Promise<Registration>
type Context = {
  location: { directory: string }
  session: { get(req: { sessionID: string }): Promise<any>; hook: Hook }
  event: { subscribe(options: { signal: AbortSignal }): AsyncIterable<any> }
  shell: { hook: Hook }
  tool: { transform(fn: (editor: Editor) => void): Promise<Registration> }
}

const aliases = new Map([["shell", "bash"], ["subagent", "task"], ["patch", "apply_patch"]])

export async function setup(ctx: Context, create = GaiaOpenCodePlugin) {
  const directory = ctx.location.directory
  const hooks = await create({ directory, client: { session: {
    get: async ({ path }: any) => ({ data: await ctx.session.get({ sessionID: path.id }) }),
  } } })
  const registrations: Registration[] = []
  const shells = new AsyncLocalStorage<Call>()
  const controller = new AbortController()
  const sessions = new Set<string>()
  const extra = new Map<string, string>()
  const lifecycle = new Set(["session.idle", "session.error", "session.deleted", "session.compacted"])
  const events = async () => {
    for await (const { type, data } of ctx.event.subscribe({ signal: controller.signal })) {
      if (!lifecycle.has(type) || !sessions.has(data?.sessionID)) continue
      if (type === "session.deleted") {
        sessions.delete(data.sessionID)
        extra.delete(data.sessionID)
      }
      try {
        await hooks.event({ event: { type, properties: data } })
      } catch (error) {
        console.error("[gaia-opencode] lifecycle event failed", type, error)
      }
    }
  }
  const dispose = async () => {
    controller.abort()
    try {
      for (const registration of registrations.splice(0).reverse()) await registration.dispose()
    } finally {
      await hooks.dispose()
    }
  }

  try {
    registrations.push(await ctx.session.hook("prompt", async ({ sessionID, messageID, prompt }) => {
      sessions.add(sessionID)
      const parts = [{ type: "text", text: prompt.text }]
      await hooks["chat.message"]({ sessionID }, { message: { id: messageID }, parts })
      // V2 stores prompt.text as user input. Keep Gaia context out of the transcript.
      extra.set(sessionID, parts.slice(1).map(part => part.text).join("\n\n"))
    }))
    registrations.push(await ctx.session.hook("context", async ({ sessionID, system }) => {
      const text = extra.get(sessionID)
      if (text) system.push({ type: "text", text })
    }))
    registrations.push(await ctx.session.hook("compaction", async ({ sessionID, system }) => {
      const context: string[] = []
      await hooks["experimental.session.compacting"]({ sessionID }, { context })
      for (const text of context) system.push({ type: "text", text })
    }))
    registrations.push(await ctx.shell.hook("create.before", async ({ cwd, env }) => {
      const current = shells.getStore()
      if (!current) throw new Error("Gaia shell lacks a bound tool call")
      await hooks["shell.env"]({ sessionID: current.sessionID, callID: current.id, cwd }, { env })
    }))
    // Wrap execution itself so a rejected policy check cannot fall through to the tool.
    registrations.push(await ctx.tool.transform(editor => {
      for (const { id } of editor.list()) editor.update(id, tool => {
        const execute = tool.execute
        tool.execute = async (input, context) => {
          const { sessionID, agent, id: callID } = context
          const record = await ctx.session.get({ sessionID })
          if (!callID || !agent || record?.id !== sessionID || record.agent !== agent) {
            throw new Error("Gaia cannot verify the OpenCode session and agent")
          }
          if (record.parentID && record.agent === "gaia-orchestrator") {
            throw new Error("Gaia cannot use a child as the orchestrator")
          }
          sessions.add(sessionID)
          // V2 turns questions into forms with custom text enabled, even when
          // custom:false is supplied. That cannot prove a signed choice.
          if (orchestratorAsks(id, input)) throw new Error("Gaia signatures require fixed choices. OpenCode 2 forms permit free text.")
          const info = { sessionID, agent, role: "assistant" }
          await hooks.event({ event: { type: "message.updated", properties: { info } } })
          const args = { ...input }
          if (id === "subagent") {
            args.subagent_type = input.agent
            if (input.sessionID) args.task_id = input.sessionID
          }
          const call = { tool: aliases.get(id) ?? id, sessionID, callID, args }
          await hooks["tool.execute.before"](call, { args })
          if (id === "subagent") {
            delete args.task_id
            delete args.subagent_type
          }
          // The host reports the child on this exact dispatch before returning its result.
          // Never infer a parent from the most recent task or a matching agent name.
          const bound = id !== "subagent" ? context : {
            ...context,
            progress: async (data: any) => {
              if (data.status === "running" && typeof data.sessionID === "string") {
                const part = { type: "tool", tool: "task", sessionID, callID,
                  state: { metadata: { sessionId: data.sessionID } } }
                await hooks.event({ event: { type: "message.part.updated", properties: { part } } })
              }
              await context.progress(data)
            },
          }
          let result
          try {
            result = id === "shell"
              ? await shells.run(context, () => execute(args, context))
              : await execute(args, bound)
          } catch (error) {
            await hooks["tool.execute.after"](call, { status: "error", error, output: "" })
            throw error
          }
          const metadata = { ...result.metadata }
          if (id === "subagent" && metadata.sessionID) metadata.sessionId = metadata.sessionID
          const text = typeof result.content === "string" ? result.content : ""
          const output = { metadata, output: text }
          await hooks["tool.execute.after"](call, output)
          if (output.output !== text) {
            if (Array.isArray(result.content)) result.content.push({ type: "text", text: output.output })
            else result.content = output.output
          }
          return result
        }
      })
    }))
    void events().catch(error => {
      if (!controller.signal.aborted) console.error("[gaia-opencode] event stream failed", error)
    })
    return dispose
  } catch (error) {
    await dispose()
    throw error
  }
}

export default { id: "gaia", setup: (ctx: Context) => setup(ctx) }
