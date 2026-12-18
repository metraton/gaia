import { randomUUID } from "node:crypto"
import { isAbsolute } from "node:path"
import { bridge } from "./bridge.ts"

const COMPACT_TOOL = "gaia_compact_when_idle"
const COMPACT_ATTEMPTS = 3
const SESSION_REMOVED = "session.deleted"

/**
 * Gaia's OpenCode 2 entry. OpenCode loads the registered directory's index and
 * reads only its default export, which must carry an id and a setup function.
 */
export default {
  id: "gaia",
  async setup(ctx: any) {
    const directory = ctx?.location?.directory
    const workspace = typeof directory === "string" && isAbsolute(directory) ? directory : undefined
    const server = randomUUID()
    const parentless = new Map<string, boolean>()
    const compactRequested = new Set<string>()
    const undelivered = new Map<string, string>()

    function report(what: string, sessionID: unknown, error: unknown): void {
      process.stderr.write(`[gaia-opencode] ${what} failed for ${sessionID}: ${error}\n`)
    }

    async function isMain(sessionID: unknown): Promise<boolean> {
      if (typeof sessionID !== "string" || !sessionID) return false
      if (!parentless.has(sessionID)) parentless.set(sessionID, !(await ctx.session.get({ sessionID }))?.parentID)
      return parentless.get(sessionID)!
    }

    async function synthetic(sessionID: string, text: unknown, description: string): Promise<void> {
      if (typeof text === "string" && text.trim()) await ctx.session.synthetic({ sessionID, text, description })
    }

    async function compactWhenIdle(sessionID: string): Promise<void> {
      for (let attempt = 1; attempt <= COMPACT_ATTEMPTS; attempt++) {
        await Bun.sleep(1000 * attempt)
        try {
          await ctx.session.compact({ sessionID })
          return
        } catch (error) {
          if (attempt === COMPACT_ATTEMPTS) {
            undelivered.set(sessionID, `Gaia could not start the compaction: ${error}. Type /compact to compact the session.`)
          }
        }
      }
    }

    await ctx.session.hook("prompt", async (event: any) => {
      const sessionID = event?.sessionID
      try {
        if (!(await isMain(sessionID))) return
        const answer = await bridge({ event: "chat.prompt", sessionID, main: true, server }, workspace)
        await synthetic(sessionID, answer.birth, "Gaia session context")
        const lines = [undelivered.get(sessionID), answer.additional_context].filter(Boolean).join("\n")
        undelivered.delete(sessionID)
        await synthetic(sessionID, lines, "Gaia notices")
      } catch (error) {
        report("the prompt context", sessionID, error)
      }
    })

    await ctx.session.hook("compaction", async (event: any) => {
      const sessionID = event?.sessionID
      try {
        const main = await isMain(sessionID)
        const answer = await bridge({ event: "session.compacting", sessionID, main, agent: event?.agent }, workspace)
        const context = answer.updated_input?.context
        for (const text of Array.isArray(context) ? context : []) {
          event.system.push(typeof event.system[0] === "string" ? text : { type: "text", text })
        }
      } catch (error) {
        report("the compaction context", sessionID, error)
      }
    })

    await ctx.session.hook("experimental.idle", async (event: any) => {
      const sessionID = event?.sessionID
      try {
        if (!(await isMain(sessionID))) return
        await bridge({ event: "session.idle", sessionID }, workspace)
      } catch (error) {
        report("the turn end", sessionID, error)
      }
      if (compactRequested.delete(sessionID)) void compactWhenIdle(sessionID)
    })

    await ctx.tool.hook("execute.after", async (event: any) => {
      if (event?.tool !== "skill") return
      const sessionID = event?.sessionID
      try {
        if (!(await isMain(sessionID))) return
        const result = { output: "", exitCode: event.status === "completed" ? 0 : 1 }
        await bridge({ event: "tool.execute.after", sessionID, tool: event.tool, input: event.input, id: event.id, result }, workspace)
      } catch (error) {
        report("the skill load record", sessionID, error)
      }
    })

    await ctx.tool.transform((editor: any) => {
      editor.add({
        name: COMPACT_TOOL,
        description:
          "Schedule a compaction of this session for when the current turn ends. Call it once, write the resume point it names, then end the turn; a refusal by the host is reported.",
        input: { type: "object", properties: {} },
        execute: async (_input: unknown, context: any) => {
          const sessionID = context?.sessionID
          if (!(await isMain(sessionID))) {
            return { content: "Compaction was not requested: only the main session can be compacted this way." }
          }
          compactRequested.add(sessionID)
          return {
            content:
              `Compaction of session ${sessionID} is scheduled for when this turn ends; if the host refuses it, ` +
              "the refusal will be reported and the user must type /compact. Before ending the turn, record the resume point: " +
              `gaia session resume-point set --session-id ${sessionID} --text "<where the work stands and what comes next>"`,
          }
        },
      })
    })

    const controller = new AbortController()
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          if (event?.type !== SESSION_REMOVED) continue
          const sessionID = event?.data?.sessionID ?? event?.data?.info?.id
          if (typeof sessionID !== "string") continue
          parentless.delete(sessionID)
          await bridge({ event: SESSION_REMOVED, sessionID }, workspace).catch((error) =>
            report("the session removal", sessionID, error),
          )
        }
      } catch (error) {
        if (!controller.signal.aborted) report("the event stream", "every session", error)
      }
    })()

    return () => {
      controller.abort()
      parentless.clear()
    }
  },
}
