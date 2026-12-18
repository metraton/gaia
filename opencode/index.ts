import { randomUUID } from "node:crypto"
import { isAbsolute } from "node:path"
import { bridge } from "./bridge.ts"

const COMPACT_TOOL = "gaia_compact_when_idle"
const COMPACT_ATTEMPTS = 3
const SESSION_REMOVED = "session.deleted"
const ROLE_ISSUER = "opencode-runtime"

type SessionInfo = { main: boolean; parentID?: string; agent?: string; forkedFrom?: string }
type Launch = { callID: string; agent: string }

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
    const sessions = new Map<string, SessionInfo>()
    const launches = new Map<string, Launch>()
    const compactRequested = new Set<string>()
    const undelivered = new Map<string, string>()

    function report(what: string, sessionID: unknown, error: unknown): void {
      process.stderr.write(`[gaia-opencode] ${what} failed for ${sessionID}: ${error}\n`)
    }

    async function info(sessionID: unknown): Promise<SessionInfo | undefined> {
      if (typeof sessionID !== "string" || !sessionID) return undefined
      if (!sessions.has(sessionID)) {
        const record = await ctx.session.get({ sessionID })
        sessions.set(sessionID, {
          main: !record?.parentID,
          parentID: record?.parentID,
          agent: record?.agent,
          forkedFrom: record?.fork?.sessionID,
        })
      }
      return sessions.get(sessionID)
    }

    async function isMain(sessionID: unknown): Promise<boolean> {
      return (await info(sessionID))?.main === true
    }

    /** The metadata rides along because a subagent result names its child session only there. */
    function resultOf(event: any): { output: string; exitCode: number; metadata: unknown } {
      const parts = Array.isArray(event?.result?.content) ? event.result.content : []
      const output = parts.map((part: any) => (typeof part?.text === "string" ? part.text : "")).join("")
      const metadata = event?.result?.metadata ?? {}
      const exit = metadata?.exit
      return { output, exitCode: typeof exit === "number" ? exit : event?.status === "completed" ? 0 : 1, metadata }
    }

    /**
     * Throws, which denies the call, unless Gaia allows this dispatch. Only a main session's agent is
     * attested, so a child that reaches a subagent tool dispatches as an ordinary agent and is refused.
     */
    async function gateDispatch(input: any, context: any): Promise<void> {
      const sessionID = context?.sessionID
      const caller = await info(sessionID)
      const resumed = input?.sessionID
      if (typeof resumed === "string" && resumed && (await info(resumed))?.parentID !== sessionID) {
        throw new Error(`Gaia refused this subagent call: session ${resumed} is not a child of this session, so it cannot be continued from here.`)
      }
      let roleContext: Record<string, unknown> | undefined
      const role = context?.agent
      if (caller?.main && typeof role === "string" && role) {
        const claim = await bridge({ event: "identity.attest", sessionID, role, issuer: ROLE_ISSUER }, workspace)
        if (claim.action !== "allow") throw new Error(claim.reason ?? "Gaia could not attest this session")
        roleContext = { role, capabilities: [], issuer: ROLE_ISSUER, attestation: claim.attestation, verified: true }
      }
      const verdict = await bridge(
        { event: "tool.execute.before", tool: "subagent", sessionID, id: context?.id, input, agent: role, roleContext, cwd: workspace },
        workspace,
      )
      if (verdict.action !== "allow") throw new Error(verdict.reason ?? "Gaia refused this subagent call")
    }

    async function startChild(sessionID: string): Promise<void> {
      const launch = launches.get(sessionID)
      if (!launch) return
      launches.delete(sessionID)
      const answer = await bridge({ event: "subagent.start", sessionID, callID: launch.callID, agent: launch.agent }, workspace)
      await synthetic(sessionID, answer.additional_context, "Gaia dispatch kernel")
    }

    async function closeChild(sessionID: string, child: SessionInfo): Promise<void> {
      const answer = await bridge({ event: "session.idle", sessionID, agent: child.agent }, workspace)
      if (answer.contract_valid === false) {
        await synthetic(sessionID, answer.repair_prompt, "Gaia contract repair")
      } else if (child.parentID) {
        await synthetic(child.parentID, answer.parent_line, "Gaia dispatch result")
      }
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
        const where = await info(sessionID)
        if (!where) return
        if (!where.main) return await startChild(sessionID)
        const answer = await bridge({ event: "chat.prompt", sessionID, main: true, server, forkedFrom: where.forkedFrom }, workspace)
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
        const where = await info(sessionID)
        if (!where) return
        if (!where.main) return await closeChild(sessionID, where)
        await bridge({ event: "session.idle", sessionID }, workspace)
      } catch (error) {
        report("the turn end", sessionID, error)
      }
      if (compactRequested.delete(sessionID)) void compactWhenIdle(sessionID)
    })

    await ctx.tool.hook("execute.after", async (event: any) => {
      const sessionID = event?.sessionID
      try {
        const where = await info(sessionID)
        if (!where || (where.main && event?.tool !== "skill" && event?.tool !== "subagent")) return
        const child = where.main ? {} : { agent: where.agent, agentID: sessionID }
        const answer = await bridge(
          { event: "tool.execute.after", sessionID, tool: event.tool, input: event.input, id: event.id, result: resultOf(event), ...child },
          workspace,
        )
        const text = answer.additional_context
        if (typeof text === "string" && text.trim() && Array.isArray(event?.result?.content)) {
          event.result.content.push({ type: "text", text })
        }
      } catch (error) {
        report(`the ${event?.tool} result record`, sessionID, error)
      }
    })

    await ctx.tool.transform((editor: any) => {
      editor.update("subagent", (tool: any) => {
        const execute = tool.execute
        tool.execute = async (input: any, context: any) => {
          await gateDispatch(input, context)
          const progress = async (data: any) => {
            if (typeof data?.sessionID === "string") launches.set(data.sessionID, { callID: context.id, agent: String(input?.agent ?? "") })
            return context.progress(data)
          }
          return execute(input, { ...context, progress })
        }
      })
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
          sessions.delete(sessionID)
          launches.delete(sessionID)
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
      sessions.clear()
      launches.clear()
    }
  },
}
